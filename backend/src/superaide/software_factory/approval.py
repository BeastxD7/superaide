"""The human sign-off gates of a factory project (ADR 0017 decision 3, #732).

An approval is decided in code, from an authenticated action of the project's owner: the caller passes the
person id the session resolved, never text. It stores who, when, which artifact version and its SHA-256, so a later
edit cannot be passed off as approved (an edit is a new version, and the approval names the old one). Nothing in
this module reads a message or a model reply, and `record_approval` is only reached from `decide`.

Gate kinds are defined for every human gate of the ADR; `prd_baseline` is decidable now, the others are named
here with the artifact they will be about and open when the phase that produces that artifact lands. The same
`decide` / `status` / `require_approved` path serves all of them."""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from typing import Literal

from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.orm import Session

from superaide.platform.audit import audit
from superaide.software_factory import prd, service
from superaide.software_factory.models import Approval, ArtifactVersion, Project

AUDIT_ACTION = "factory_approval"


class GateError(service.FactoryError):
    """A refused sign-off or a refused move past a gate."""


class NotYourProject(GateError):
    """The project does not exist for this person: unknown, or another owner's (the same answer for both)."""


class StaleApproval(GateError):
    """The hash the person saw is not the hash of the version that is current now."""


class GateClosed(GateError):
    """This gate has nothing to sign yet (its phase has not been built)."""


class BaselineNotApproved(GateError):
    """The PRD is not finalized, was never signed, was rejected, or was edited after it was signed."""


@dataclass(frozen=True)
class Gate:
    kind: str
    label: str
    artifact_kind: str  # what the sign-off is about
    artifact_name: str
    open: bool  # decidable now


GATES: dict[str, Gate] = {
    g.kind: g
    for g in (
        Gate("prd_baseline", "PRD baseline sign-off", "requirements", prd.PRD_NAME, True),
        Gate("plan", "Plan approval", "tasks", "Plan", False),
        Gate("price_timeline", "Price and timeline commitment", "other", "Commitment", False),
        Gate("change_order", "Change order", "other", "Change order", False),
        Gate("security_choice", "Security-sensitive choice", "design", "Security decision", False),
        Gate("deploy", "Production deploy", "other", "Deploy", False),
        Gate("acceptance", "Client acceptance", "other", "Acceptance", False),
    )
}
assert set(GATES) == set(service.APPROVAL_KINDS)

State = Literal["not_ready", "awaiting", "approved", "rejected", "stale"]


class GateStatus(BaseModel):
    kind: str
    state: State
    version: int | None = None  # the current version of the artifact
    content_hash: str = ""  # what the person must pass back to sign exactly this
    approved_by_person_id: uuid.UUID | None = None
    decided_at: str | None = None


def _project_of(session: Session, project_id: uuid.UUID, person_id: uuid.UUID) -> Project:
    project = service.get_project(session, project_id)
    if project is None or project.owner_person_id != person_id:
        raise NotYourProject("unknown project")
    return project


def _subject(session: Session, project_id: uuid.UUID, gate: Gate) -> ArtifactVersion | None:
    artifact = prd._artifact(session, project_id, gate.artifact_kind, gate.artifact_name)
    return service.latest_version(session, artifact.id) if artifact else None


def _ready(session: Session, kind: str, version: ArtifactVersion | None) -> str:
    """'' when the current version may be signed, else why not. The PRD gate needs a finalized PRD."""
    if version is None:
        return "there is nothing to sign yet"
    if kind == "prd_baseline" and not prd.PrdDoc.model_validate_json(version.content).finalized:
        return "the PRD is not finalized"
    return ""


def _decisions(session: Session, project_id: uuid.UUID, kind: str) -> list[Approval]:
    return list(
        session.scalars(
            select(Approval)
            .where(Approval.project_id == project_id, Approval.kind == kind)
            .order_by(Approval.created_at.desc(), Approval.id.desc())
        )
    )


def decide(
    session: Session,
    project_id: uuid.UUID,
    kind: str,
    decision: Literal["approved", "rejected"],
    person_id: uuid.UUID,
    content_hash: str,
    note: str = "",
) -> Approval:
    """Sign or reject the current version of the gate's artifact. `person_id` is the authenticated owner and
    `content_hash` the hash they were shown; both are checked here, in code. Signing the same version twice returns
    the first record."""
    gate = GATES.get(kind)
    if gate is None or decision not in service.APPROVAL_DECISIONS:
        raise GateError("unknown gate or decision")
    _project_of(session, project_id, person_id)
    if not gate.open:
        raise GateClosed(f"{gate.label} is not open yet")
    service._locked_project(session, project_id)
    version = _subject(session, project_id, gate)
    why = _ready(session, kind, version)
    if why or version is None:
        raise GateError(f"cannot decide {gate.label}: {why}")
    if content_hash != version.content_hash:
        raise StaleApproval("that is not the current version; reload and read the latest before signing")
    prior = _decisions(session, project_id, kind)
    if prior and prior[0].artifact_version_id == version.id and prior[0].decision == decision:
        return prior[0]
    row = service.record_approval(session, project_id, kind, decision, person_id, version, note)
    audit(
        session,
        "owner",
        AUDIT_ACTION,
        project_id=project_id,
        gate=kind,
        decision=decision,
        decided_by_person_id=person_id,
        artifact_version=version.version,
        content_hash=version.content_hash,
    )
    return row


def status(session: Session, project_id: uuid.UUID, kind: str = "prd_baseline") -> GateStatus:
    gate = GATES[kind]
    version = _subject(session, project_id, gate)
    if version is None:
        return GateStatus(kind=kind, state="not_ready")
    decisions = _decisions(session, project_id, kind)
    current = next((d for d in decisions if d.artifact_version_id == version.id), None)
    ready = not _ready(session, kind, version)
    if current is not None:
        state: State = "approved" if current.decision == "approved" else "rejected"
        # a row edited behind the app's back no longer counts as signed
        if state == "approved" and (not ready or not service.verify(version)):
            state = "stale"
        return GateStatus(
            kind=kind,
            state=state,
            version=version.version,
            content_hash=version.content_hash,
            approved_by_person_id=current.decided_by_person_id if state == "approved" else None,
            decided_at=current.created_at.isoformat(),
        )
    stale = any(d.decision == "approved" for d in decisions)
    state = "stale" if stale else ("awaiting" if ready else "not_ready")
    return GateStatus(kind=kind, state=state, version=version.version, content_hash=version.content_hash)


def require_approved(session: Session, project: Project | uuid.UUID, kind: str) -> Approval:
    """The signed approval of the current version, or `BaselineNotApproved`."""
    project_id = project.id if isinstance(project, Project) else project
    st = status(session, project_id, kind)
    if st.state != "approved":
        raise BaselineNotApproved(f"{GATES[kind].label} is missing: state is {st.state}")
    version = _subject(session, project_id, GATES[kind])
    return next(d for d in _decisions(session, project_id, kind) if version and d.artifact_version_id == version.id)


def require_approved_baseline(session: Session, project: Project | uuid.UUID) -> Approval:
    """The check every Phase 2 step makes: the PRD is finalized, signed by its owner, and unchanged since."""
    return require_approved(session, project, "prd_baseline")
