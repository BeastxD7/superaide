"""Write and read the factory's records. Code decides every state change; nothing here calls a model."""

from __future__ import annotations

import hashlib
import uuid
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from superaide.platform.audit import audit
from superaide.software_factory.models import (
    APPROVAL_DECISIONS,
    APPROVAL_KINDS,
    ARTIFACT_KINDS,
    Approval,
    Artifact,
    ArtifactVersion,
    FactoryEvent,
    Project,
    Run,
    Step,
)

MAX_LIST = 100

# Project-scoped memory does not exist yet (ADR 0017 decision 4, phase 1 later issue). Whatever will hold a
# project's memory registers here and is called, inside the same transaction, before the project row goes.
Purger = Callable[[Session, uuid.UUID], int]
PROJECT_PURGERS: dict[str, Purger] = {}


class FactoryError(ValueError):
    """A refused write: unknown kind, a missing project or a hash that does not match."""


def content_hash(content: str) -> str:
    return hashlib.sha256(content.encode("utf-8")).hexdigest()


def create_project(session: Session, owner_person_id: uuid.UUID, name: str, summary: str = "") -> Project:
    name = name.strip()
    if not name:
        raise FactoryError("a project needs a name")
    project = Project(owner_person_id=owner_person_id, name=name[:120], summary=summary)
    session.add(project)
    session.flush()
    record_event(session, project.id, "project_created", actor="owner", name=project.name)
    return project


def get_project(session: Session, project_id: uuid.UUID) -> Project | None:
    return session.get(Project, project_id)


def list_projects(session: Session, limit: int = 50) -> list[Project]:
    stmt = select(Project).order_by(Project.created_at.desc(), Project.id.desc()).limit(min(max(limit, 1), MAX_LIST))
    return list(session.scalars(stmt))


def _locked_project(session: Session, project_id: uuid.UUID) -> Project:
    project = session.scalar(select(Project).where(Project.id == project_id).with_for_update())
    if project is None:
        raise FactoryError("unknown project")
    return project


def record_event(
    session: Session,
    project_id: uuid.UUID,
    kind: str,
    actor: str,
    run_id: uuid.UUID | None = None,
    step_id: uuid.UUID | None = None,
    **payload: Any,
) -> FactoryEvent:
    """Append to the project's log. The project row is locked so two writers never take the same `seq`."""
    _locked_project(session, project_id)
    seq = (
        session.scalar(
            select(func.coalesce(func.max(FactoryEvent.seq), 0)).where(FactoryEvent.project_id == project_id)
        )
        or 0
    )
    row = FactoryEvent(
        project_id=project_id, run_id=run_id, step_id=step_id, seq=seq + 1, kind=kind, actor=actor, payload=payload
    )
    session.add(row)
    session.flush()
    return row


def events(session: Session, project_id: uuid.UUID, after_seq: int = 0, limit: int = 100) -> list[FactoryEvent]:
    stmt = (
        select(FactoryEvent)
        .where(FactoryEvent.project_id == project_id, FactoryEvent.seq > after_seq)
        .order_by(FactoryEvent.seq)
        .limit(min(max(limit, 1), MAX_LIST))
    )
    return list(session.scalars(stmt))


# Phase 2 and later (ADR 0017): nothing past the PRD starts on a baseline the owner has not signed.
GATED_PHASES = ("design", "build", "review", "deliver")


def start_run(session: Session, project_id: uuid.UUID, phase: str) -> Run:
    _locked_project(session, project_id)
    if phase in GATED_PHASES:
        from superaide.software_factory.approval import require_approved_baseline

        require_approved_baseline(session, project_id)
    run = Run(project_id=project_id, phase=phase, state="running", started_at=datetime.now(UTC))
    session.add(run)
    session.flush()
    record_event(session, project_id, "run_started", actor="system", run_id=run.id, phase=phase)
    return run


def add_step(session: Session, run: Run, role: str, name: str, idempotency_key: str) -> Step:
    """Idempotent: the same key in the same run returns the step that already exists."""
    if run.phase in GATED_PHASES:  # the baseline may have gone stale since the run started
        from superaide.software_factory.approval import require_approved_baseline

        require_approved_baseline(session, run.project_id)
    existing = session.scalar(select(Step).where(Step.run_id == run.id, Step.idempotency_key == idempotency_key))
    if existing is not None:
        return existing
    seq = session.scalar(select(func.coalesce(func.max(Step.seq), 0)).where(Step.run_id == run.id)) or 0
    step = Step(
        project_id=run.project_id, run_id=run.id, seq=seq + 1, role=role, name=name, idempotency_key=idempotency_key
    )
    session.add(step)
    session.flush()
    return step


def finish_step(session: Session, step: Step, state: str) -> Step:
    if state not in ("succeeded", "failed", "skipped"):
        raise FactoryError("a step finishes as succeeded, failed or skipped")
    step.state = state
    step.finished_at = datetime.now(UTC)
    session.flush()
    record_event(session, step.project_id, f"step_{state}", actor="system", run_id=step.run_id, step_id=step.id)
    return step


def save_artifact(
    session: Session, project_id: uuid.UUID, kind: str, name: str, content: str, author: str
) -> ArtifactVersion:
    """Store `content` as the next version of the named artifact. The same text again returns the latest version
    (no new row); a changed text is a new version carrying its hash and the hash it replaces. Never an update."""
    if kind not in ARTIFACT_KINDS:
        raise FactoryError(f"unknown artifact kind {kind!r}")
    _locked_project(session, project_id)
    artifact = session.scalar(
        select(Artifact).where(Artifact.project_id == project_id, Artifact.kind == kind, Artifact.name == name)
    )
    if artifact is None:
        artifact = Artifact(project_id=project_id, kind=kind, name=name)
        session.add(artifact)
        session.flush()
    latest = latest_version(session, artifact.id)
    digest = content_hash(content)
    if latest is not None and latest.content_hash == digest:
        return latest
    row = ArtifactVersion(
        project_id=project_id,
        artifact_id=artifact.id,
        version=(latest.version + 1) if latest else 1,
        content=content,
        content_hash=digest,
        parent_hash=latest.content_hash if latest else "",
        author=author[:40],
    )
    session.add(row)
    session.flush()
    record_event(
        session,
        project_id,
        "artifact_saved",
        actor=author[:40],
        artifact=name,
        version=row.version,
        content_hash=digest,
    )
    return row


def latest_version(session: Session, artifact_id: uuid.UUID) -> ArtifactVersion | None:
    return session.scalar(
        select(ArtifactVersion)
        .where(ArtifactVersion.artifact_id == artifact_id)
        .order_by(ArtifactVersion.version.desc())
    )


def versions(session: Session, artifact_id: uuid.UUID) -> list[ArtifactVersion]:
    return list(
        session.scalars(
            select(ArtifactVersion).where(ArtifactVersion.artifact_id == artifact_id).order_by(ArtifactVersion.version)
        )
    )


def verify(version: ArtifactVersion) -> bool:
    """True when the stored text still matches its hash (a row edited behind the app's back does not)."""
    return content_hash(version.content) == version.content_hash


def record_approval(
    session: Session,
    project_id: uuid.UUID,
    kind: str,
    decision: str,
    decided_by_person_id: uuid.UUID,
    version: ArtifactVersion | None = None,
    note: str = "",
) -> Approval:
    """A human gate, stored. It copies the hash of the version it is about, so a later edit cannot be passed off
    as approved: the approval names the exact text."""
    if kind not in APPROVAL_KINDS or decision not in APPROVAL_DECISIONS:
        raise FactoryError("unknown approval kind or decision")
    if version is not None and version.project_id != project_id:
        raise FactoryError("that artifact version belongs to another project")
    if version is not None and not verify(version):
        raise FactoryError("the artifact version no longer matches its hash")
    row = Approval(
        project_id=project_id,
        artifact_version_id=version.id if version else None,
        kind=kind,
        decision=decision,
        content_hash=version.content_hash if version else "",
        decided_by_person_id=decided_by_person_id,
        note=note[:500],
    )
    session.add(row)
    session.flush()
    record_event(
        session, project_id, f"approval_{decision}", actor="owner", approval_kind=kind, content_hash=row.content_hash
    )
    return row


def approvals(session: Session, project_id: uuid.UUID) -> list[Approval]:
    return list(
        session.scalars(select(Approval).where(Approval.project_id == project_id).order_by(Approval.created_at))
    )


def delete_project(session: Session, project_id: uuid.UUID) -> dict[str, int]:
    """The per-project erase: really deletes the project, its runs, steps, artifact versions, approvals and event
    log (the database lets the immutable tables go only as part of this cascade), after the registered memory
    purgers have run. Returns what was removed, by table. Leaves one audit row with counts and no content."""
    project = _locked_project(session, project_id)
    counts = {
        table.__tablename__: session.scalar(
            select(func.count()).select_from(table).where(table.project_id == project_id)
        )
        or 0
        for table in (Run, Step, Artifact, ArtifactVersion, Approval, FactoryEvent)
    }
    for name, purge in PROJECT_PURGERS.items():
        counts[name] = purge(session, project_id)
    session.execute(delete(Project).where(Project.id == project.id))
    session.expire_all()
    audit(session, "owner", "factory_project_deleted", project_id=str(project_id), removed=counts)
    return counts
