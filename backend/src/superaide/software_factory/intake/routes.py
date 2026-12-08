"""The client intake chat API (#729). Owner-only (the account that hired the agent is the client of its own
studio), CSRF-checked, per instance. A minimal surface for the chat page (#735): start a project, read the
conversation, send a message, press "That's all"."""

from __future__ import annotations

import uuid
from collections.abc import Callable
from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field

from superaide.app.deps import owner_person_id
from superaide.brain.api import AgentFrozen, BudgetExceeded
from superaide.identity.auth.deps import reject_nul_text, require_csrf_header
from superaide.platform.audit import audit
from superaide.platform.db.session import session_scope
from superaide.software_factory import service as factory
from superaide.software_factory.intake import checklist as cl
from superaide.software_factory.intake import service as intake
from superaide.software_factory.models import Project

PAUSED = "The analyst is paused right now. {why} Your conversation is saved as it was; try again later."


class StartBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=120)


class TurnBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    text: str = Field(min_length=1, max_length=cl.MAX_TEXT)


def view(project: Project, st: intake.State, **extra: Any) -> dict[str, Any]:
    return {
        "project_id": str(project.id),
        "name": project.name,
        "phase": st.phase,
        "turns_used": st.client_turns,
        "turns_max": cl.MAX_CLIENT_TURNS,
        "checklist": [
            {
                "key": i.key,
                "label": i.label,
                "status": st.items[i.key].status,
                "answer": st.items[i.key].answer,
                "reason": st.items[i.key].reason,
            }
            for i in cl.ITEMS
        ],  # fmt: skip
        "open": st.open_keys,
        "next_question": intake.next_question(st),
        "can_confirm": st.covered and not st.confirmed,
        "transcript": [{"who": who, "text": text} for who, text in st.transcript],
        "notice": cl.NOTICE,
        **extra,
    }


def make_router(get_agent: Callable[[], Any]) -> APIRouter:
    router = APIRouter(
        prefix="/app/factory/projects",
        tags=["Owner: software factory"],
        dependencies=[Depends(require_csrf_header), Depends(reject_nul_text)],
    )

    def refused(exc: intake.IntakeError) -> HTTPException:
        return HTTPException(exc.status, str(exc))

    def model_ready() -> bool:
        """A real model, or a scripted one in tests; the offline echo cannot interview anyone."""
        from superaide.brain.wiring import brain_ready, demo_responder

        agent = get_agent()
        return brain_ready(agent.settings) or getattr(agent.llm, "responder", None) is not demo_responder

    @router.post("", summary="Start a project and its intake chat", description="Opens the conversation.")
    def start(body: StartBody, person_id: uuid.UUID = Depends(owner_person_id)) -> dict[str, Any]:
        with session_scope() as s:
            try:
                project = intake.start(s, person_id, body.name)
            except factory.FactoryError as exc:
                raise HTTPException(422, str(exc)) from exc
            audit(s, "owner", "factory_intake_started", project_id=str(project.id))  # an id, never the words
            return view(project, intake.load(s, project.id))

    @router.get("/{project_id}/intake", summary="The intake conversation and checklist")
    def get_intake(project_id: uuid.UUID, person_id: uuid.UUID = Depends(owner_person_id)) -> dict[str, Any]:
        with session_scope() as s:
            try:
                project = intake.mine(s, person_id, project_id)
                st = intake.load(s, project.id)
            except intake.IntakeError as exc:
                raise refused(exc) from exc
            if not st.started:
                raise HTTPException(404, "Not found")
            return view(project, st)

    @router.post("/{project_id}/intake/turn", summary="Say something to the analyst")
    def turn(project_id: uuid.UUID, body: TurnBody, person_id: uuid.UUID = Depends(owner_person_id)) -> dict[str, Any]:
        agent = get_agent()
        with session_scope() as s:
            try:
                project = intake.mine(s, person_id, project_id, lock=True)
                if not model_ready():
                    st = intake.load(s, project.id)
                    return view(project, st, paused=True, message=PAUSED.format(why="No AI model is connected."))
                result = intake.take_turn(s, agent.llm, agent.settings.model_chat, project, body.text)
            except intake.IntakeError as exc:
                raise refused(exc) from exc
            except (BudgetExceeded, AgentFrozen) as exc:
                st = intake.load(s, project.id)
                return view(project, st, paused=True, message=PAUSED.format(why=str(exc)))
            return view(project, intake.load(s, project.id), paused=False, reply=result.reply, refused=result.refused)

    @router.post(
        "/{project_id}/intake/confirm",
        summary="That's all: end the intake",
        description="Only when every topic is covered.",
    )
    def confirm(project_id: uuid.UUID, person_id: uuid.UUID = Depends(owner_person_id)) -> dict[str, Any]:
        with session_scope() as s:
            try:
                project = intake.mine(s, person_id, project_id, lock=True)
                intake.confirm(s, project)
            except intake.IntakeError as exc:
                raise refused(exc) from exc
            audit(s, "owner", "factory_intake_confirmed", project_id=str(project.id))
            return view(project, intake.load(s, project.id))

    return router
