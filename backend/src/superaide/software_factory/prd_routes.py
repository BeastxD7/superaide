"""/app/factory: the owner's project list and the PRD review screens (#735).

Owner only, CSRF-checked, per instance. Another owner's project is a 404, the same as an unknown one. Everything the
screen enables or disables (draft, finalize, sign) is decided here from the stored PRD and the gate status; the
page only shows the reason. The model drafts text through `prd.draft_prd`; it never finalizes or signs."""

from __future__ import annotations

import uuid
from collections.abc import Callable
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from superaide.app.deps import owner_person_id
from superaide.brain.api import AgentFrozen, BudgetExceeded
from superaide.identity.auth.deps import reject_nul_text, require_csrf_header
from superaide.platform.audit import audit
from superaide.platform.db.session import session_scope
from superaide.platform.pagination import Page, SortKey, bind_for, cursor_param, limit_param, paginate
from superaide.software_factory import approval, prd, service
from superaide.software_factory.intake import checklist as cl
from superaide.software_factory.intake import service as intake
from superaide.software_factory.intake.routes import PAUSED, model_ready
from superaide.software_factory.models import Approval, FactoryEvent, Project

Stage = Literal["intake", "prd", "approved", "stale", "rejected"]


class ProjectOut(BaseModel):
    project_id: uuid.UUID
    name: str
    stage: Stage
    created_at: str


class AnswerBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    answer: str = Field(min_length=1, max_length=2000)


class RetireBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    reason: str = Field("", max_length=300)


def _mine(s: Session, person: uuid.UUID, project_id: uuid.UUID) -> Project:
    project = service.get_project(s, project_id)
    if project is None or project.owner_person_id != person:
        raise HTTPException(404, "No such project.")
    return project


def _stages(s: Session, projects: list[Project]) -> dict[uuid.UUID, Stage]:
    """One query for who finished intake and one for who has a sign-off, then the real gate status only for the
    few projects that were ever signed: the list stays a fixed number of queries however many projects there are."""
    ids = [p.id for p in projects]
    confirmed = set(
        s.scalars(
            select(FactoryEvent.project_id).where(
                FactoryEvent.project_id.in_(ids), FactoryEvent.kind == "intake_confirmed"
            )
        )
    )
    signed = set(
        s.scalars(select(Approval.project_id).where(Approval.project_id.in_(ids), Approval.kind == "prd_baseline"))
    )
    out: dict[uuid.UUID, Stage] = {}
    for p in projects:
        if p.id in signed:
            state = approval.status(s, p.id).state
            out[p.id] = state if state in ("approved", "stale", "rejected") else "prd"
        else:
            out[p.id] = "prd" if p.id in confirmed else "intake"
    return out


def _notes(s: Session, project_id: uuid.UUID, doc: prd.PrdDoc) -> str:
    """What the client said, as data for the drafting call: each topic's answer, then answered clarifications."""
    st = intake.load(s, project_id)
    lines = []
    for item in cl.ITEMS:
        e = st.items[item.key]
        if e.status == cl.ANSWERED:
            lines.append(f"{item.label}: {e.answer}")
        elif e.status == cl.NOT_APPLICABLE:
            lines.append(f"{item.label}: not applicable ({e.reason})")
    lines += [f"Clarification, {q.text} -> {q.answer}" for q in doc.questions if q.status == "resolved"]
    return "\n".join(lines)


def _view(s: Session, project: Project) -> dict[str, Any]:
    doc = prd.load(s, project.id)
    problems = prd.check(doc)
    st = intake.load(s, project.id)
    baseline = approval.status(s, project.id)
    has_prd = bool(doc.requirements or doc.questions)
    open_q = [q for q in doc.questions if q.status == "open"]
    if not has_prd:
        finalize_block = "Draft the PRD first."
    elif doc.finalized:
        finalize_block = "This version is already finalized."
    elif problems.markers:
        finalize_block = f"{len(problems.markers)} question(s) still need your answer."
    elif problems.requirements_without_scenarios:
        finalize_block = "Every requirement needs an acceptance scenario: " + ", ".join(
            problems.requirements_without_scenarios
        )
    elif problems.empty:
        finalize_block = "There are no requirements yet."
    else:
        finalize_block = ""
    approve_block = {
        "not_ready": "Finalize the PRD first: it cannot be signed while questions remain or it is unfinished.",
        "approved": "This version is already signed.",
        "rejected": "This version was rejected. Change the PRD and finalize it again.",
        "awaiting": "",
        "stale": ""
        if doc.finalized
        else "The PRD changed after you signed it. Finalize it again, then sign the new version.",
    }[baseline.state]
    return {
        "project_id": str(project.id),
        "name": project.name,
        "intake_confirmed": st.confirmed,
        "has_prd": has_prd,
        "finalized": doc.finalized,
        "requirements": [r.model_dump() for r in doc.requirements],
        "assumptions": [a.model_dump() for a in doc.assumptions],
        "decisions": [d.model_dump() for d in doc.decisions],
        "questions": [q.model_dump() for q in doc.questions],
        "open_questions": len(open_q),
        "problems": {**problems.model_dump(), "ready": problems.ready},
        "client_view": prd.client_view(s, project.id) if doc.finalized else prd.render_client_view(doc),
        "baseline": baseline.model_dump(mode="json"),
        "draft_blocked_reason": ""
        if st.confirmed
        else "Finish the interview first: press That's all when every topic is covered.",
        "finalize_blocked_reason": finalize_block,
        "approve_blocked_reason": approve_block,
    }


def make_router(get_agent: Callable[[], Any]) -> APIRouter:
    router = APIRouter(
        prefix="/app/factory/projects",
        tags=["Owner: software factory"],
        dependencies=[Depends(require_csrf_header), Depends(reject_nul_text)],
    )

    def refused(exc: service.FactoryError) -> HTTPException:
        return HTTPException(409, str(exc))

    @router.get("", summary="The owner's projects, newest first", response_model=Page[ProjectOut])
    def list_projects(
        limit: int = limit_param(25, 100),
        cursor: str | None = cursor_param(),
        person: uuid.UUID = Depends(owner_person_id),
    ) -> Page[ProjectOut]:
        with session_scope() as s:
            stmt = select(Project).where(Project.owner_person_id == person)
            page = paginate(
                s,
                stmt,
                [SortKey(Project.created_at), SortKey(Project.id)],
                endpoint="factory_projects",
                bind=bind_for(str(person)),
                limit=limit,
                cursor=cursor,
                build=lambda p: p,
            )
            stages = _stages(s, list(page.items)) if page.items else {}
            return Page[ProjectOut](
                items=[
                    ProjectOut(project_id=p.id, name=p.name, stage=stages[p.id], created_at=p.created_at.isoformat())
                    for p in page.items
                ],
                next_cursor=page.next_cursor,
                has_more=page.has_more,
                total_estimate=None,
            )

    @router.get("/{project_id}/prd", summary="The PRD, what blocks finishing it and where its sign-off stands")
    def get_prd(project_id: uuid.UUID, person: uuid.UUID = Depends(owner_person_id)) -> dict[str, Any]:
        with session_scope() as s:
            return _view(s, _mine(s, person, project_id))

    @router.post("/{project_id}/prd/draft", summary="Have the analyst draft the PRD from the confirmed interview")
    def draft(project_id: uuid.UUID, person: uuid.UUID = Depends(owner_person_id)) -> dict[str, Any]:
        agent = get_agent()
        with session_scope() as s:
            project = _mine(s, person, project_id)
            service._locked_project(s, project.id)
            if not intake.load(s, project.id).confirmed:
                raise HTTPException(409, "Finish the interview first: press That's all when every topic is covered.")
            if not model_ready(agent):
                return {**_view(s, project), "paused": True, "message": PAUSED.format(why="No AI model is connected.")}
            try:
                prd.draft_prd(
                    s, project.id, agent.llm, agent.settings.model_chat, _notes(s, project.id, prd.load(s, project.id))
                )
            except (BudgetExceeded, AgentFrozen) as exc:
                return {**_view(s, project), "paused": True, "message": PAUSED.format(why=str(exc))}
            except service.FactoryError as exc:
                raise refused(exc) from exc
            audit(s, "owner", "factory_prd_drafted", project_id=str(project.id))
            return {**_view(s, project), "paused": False}

    @router.post(
        "/{project_id}/prd/questions/{question_id}/answer",
        summary="Answer an open [NEEDS CLARIFICATION] question",
    )
    def answer(
        project_id: uuid.UUID, question_id: str, body: AnswerBody, person: uuid.UUID = Depends(owner_person_id)
    ) -> dict[str, Any]:
        with session_scope() as s:
            project = _mine(s, person, project_id)
            try:
                prd.answer_question(s, project.id, question_id[:20], body.answer)
            except service.FactoryError as exc:
                raise HTTPException(422, str(exc)) from exc
            return _view(s, project)

    @router.post("/{project_id}/prd/requirements/{requirement_id}/retire", summary="Take a requirement out of scope")
    def retire(
        project_id: uuid.UUID, requirement_id: str, body: RetireBody, person: uuid.UUID = Depends(owner_person_id)
    ) -> dict[str, Any]:
        with session_scope() as s:
            project = _mine(s, person, project_id)
            try:
                prd.retire_requirement(s, project.id, requirement_id[:20], body.reason)
            except service.FactoryError as exc:
                raise HTTPException(422, str(exc)) from exc
            audit(
                s, "owner", "factory_requirement_retired", project_id=str(project.id), requirement=requirement_id[:20]
            )
            return _view(s, project)

    @router.post(
        "/{project_id}/prd/finalize",
        summary="Finalize the PRD so it can be signed",
        description="Refused while any [NEEDS CLARIFICATION] question is open, a requirement has no acceptance "
        "scenario, or there is nothing to build.",
    )
    def finalize(project_id: uuid.UUID, person: uuid.UUID = Depends(owner_person_id)) -> dict[str, Any]:
        with session_scope() as s:
            project = _mine(s, person, project_id)
            try:
                prd.finalize(s, project.id, author="owner")
            except service.FactoryError as exc:
                raise refused(exc) from exc
            audit(s, "owner", "factory_prd_finalized", project_id=str(project.id))
            return _view(s, project)

    return router
