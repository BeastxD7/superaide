"""/app/factory: the owner's sign-off of a project's PRD baseline, and the record of every approval (#732).

Owner only (the signed-in account that hired the agent and owns the project), CSRF-checked. Another owner's project
is a 404, the same as an unknown one. The decision is the request itself: the body names the decision and the hash
of the version the owner read, and code compares that hash with the current version. No message text decides."""

from __future__ import annotations

import uuid
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select

from superaide.app.deps import owner_person_id
from superaide.identity.auth.deps import reject_nul_text, require_csrf_header
from superaide.platform.db.session import session_scope
from superaide.platform.pagination import Page, SortKey, bind_for, cursor_param, limit_param, paginate
from superaide.software_factory import approval, service
from superaide.software_factory.models import Approval


class DecisionBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    decision: Literal["approved", "rejected"]
    content_hash: str = Field(min_length=64, max_length=64, pattern="^[0-9a-f]{64}$")
    note: str = Field("", max_length=500)


class ApprovalOut(BaseModel):
    id: uuid.UUID
    kind: str
    decision: str
    artifact_version_id: uuid.UUID | None
    content_hash: str
    decided_by_person_id: uuid.UUID
    decided_at: str
    note: str


def _out(row: Approval) -> ApprovalOut:
    return ApprovalOut(
        id=row.id,
        kind=row.kind,
        decision=row.decision,
        artifact_version_id=row.artifact_version_id,
        content_hash=row.content_hash,
        decided_by_person_id=row.decided_by_person_id,
        decided_at=row.created_at.isoformat(),
        note=row.note,
    )


def _no_project() -> HTTPException:
    return HTTPException(404, "No such project.")


def make_router() -> APIRouter:
    router = APIRouter(
        prefix="/app/factory/projects/{project_id}",
        tags=["Owner: Software factory"],
        dependencies=[Depends(require_csrf_header), Depends(reject_nul_text)],
    )

    @router.get(
        "/baseline",
        summary="Where the PRD baseline sign-off stands",
        description="not_ready, awaiting (finalized, unsigned), approved, rejected or stale (edited since it was "
        "signed). `content_hash` is what to pass back to sign exactly that version.",
    )
    def baseline(project_id: uuid.UUID, person: uuid.UUID = Depends(owner_person_id)) -> approval.GateStatus:
        with session_scope() as s:
            project = service.get_project(s, project_id)
            if project is None or project.owner_person_id != person:
                raise _no_project()
            return approval.status(s, project_id, "prd_baseline")

    @router.post(
        "/approvals/prd-baseline",
        summary="Sign or reject the PRD baseline",
        description="Needs a finalized PRD and the hash of the current version. A stale hash is a 409. Stores who, "
        "when, the version and its hash, and writes an audit line.",
    )
    def decide_baseline(
        project_id: uuid.UUID, body: DecisionBody, person: uuid.UUID = Depends(owner_person_id)
    ) -> ApprovalOut:
        with session_scope() as s:
            try:
                row = approval.decide(
                    s, project_id, "prd_baseline", body.decision, person, body.content_hash, body.note
                )
            except approval.NotYourProject:
                raise _no_project() from None
            except approval.GateError as e:
                raise HTTPException(409, str(e)) from None
            return _out(row)

    @router.get(
        "/approvals",
        summary="Every sign-off of this project, newest first",
        response_model=Page[ApprovalOut],
    )
    def list_approvals(
        project_id: uuid.UUID,
        limit: int = limit_param(25, 100),
        cursor: str | None = cursor_param(),
        person: uuid.UUID = Depends(owner_person_id),
    ) -> Page[ApprovalOut]:
        with session_scope() as s:
            project = service.get_project(s, project_id)
            if project is None or project.owner_person_id != person:
                raise _no_project()
            stmt = select(Approval).where(Approval.project_id == project_id)
            return paginate(
                s,
                stmt,
                [SortKey(Approval.created_at), SortKey(Approval.id)],
                endpoint="factory_approvals",
                bind=bind_for(f"{person}:{project_id}"),
                limit=limit,
                cursor=cursor,
                build=_out,
            )

    return router
