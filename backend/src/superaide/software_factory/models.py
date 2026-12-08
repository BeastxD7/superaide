"""Tables of the software factory (ADR 0017, #728). Per agent instance (`Scoped`), under Row-Level Security.

Code writes every row; the model only proposes text that code stores as an artifact version. Three tables are
immutable at the database too (a trigger refuses UPDATE everywhere and DELETE unless the project itself is being
deleted): `factory_artifact_version`, `factory_event` and `factory_approval`. The same triggers are installed by
`Base.metadata.create_all` (tests) and by the Alembic revision (`TRIGGER_DDL`)."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import (
    BigInteger,
    Boolean,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    event,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column
from sqlalchemy.schema import DDL

from superaide.platform.db.models import Base, Scoped

PROJECT_STATES = ("draft", "active", "delivered", "archived")
RUN_STATES = ("pending", "running", "waiting", "succeeded", "failed", "cancelled")
STEP_STATES = ("pending", "running", "succeeded", "failed", "skipped")
ARTIFACT_KINDS = ("requirements", "design", "tasks", "other")
# The human gates of ADR 0017 decision 3.
APPROVAL_KINDS = (
    "prd_baseline",
    "plan",
    "price_timeline",
    "change_order",
    "security_choice",
    "deploy",
    "acceptance",
)
APPROVAL_DECISIONS = ("approved", "rejected")

MEMORY_KINDS = ("fact", "decision", "constraint", "preference", "document", "instruction_file")
MEMORY_SOURCES = ("chat", "owner", "document", "client_file")
MEMORY_AUDIENCES = ("project", "owner")

IMMUTABLE_TABLES = ("factory_artifact_version", "factory_event", "factory_approval")

GUARD_FUNCTION_DDL = """
CREATE OR REPLACE FUNCTION factory_immutable() RETURNS trigger AS $$
BEGIN
    -- A delete is allowed only as the cascade of deleting the project itself (the per-project erase).
    IF TG_OP = 'DELETE' AND NOT EXISTS (SELECT 1 FROM factory_project WHERE id = OLD.project_id) THEN
        RETURN OLD;
    END IF;
    RAISE EXCEPTION USING MESSAGE = TG_TABLE_NAME || ' is append-only: ' || TG_OP || ' refused';
END $$ LANGUAGE plpgsql
"""


def trigger_ddl(table: str) -> str:
    return (
        f"CREATE TRIGGER {table}_immutable BEFORE UPDATE OR DELETE ON {table} "
        "FOR EACH ROW EXECUTE FUNCTION factory_immutable()"
    )


def _now() -> datetime:
    from datetime import UTC

    return datetime.now(UTC)


class Project(Scoped, Base):
    __tablename__ = "factory_project"
    __table_args__ = (Index("ix_factory_project_agent_created", "agent_id", "created_at", "id"),)

    owner_person_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("person.id"))
    name: Mapped[str] = mapped_column(String(120))
    summary: Mapped[str] = mapped_column(Text, default="")
    state: Mapped[str] = mapped_column(String(12), default="draft")
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=_now, onupdate=_now)


class Run(Scoped, Base):
    """One execution of the pipeline for a project."""

    __tablename__ = "factory_run"
    __table_args__ = (Index("ix_factory_run_project", "project_id", "created_at", "id"),)

    project_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("factory_project.id", ondelete="CASCADE"))
    phase: Mapped[str] = mapped_column(String(24))  # intake | prd | design | build | review | deliver
    state: Mapped[str] = mapped_column(String(12), default="pending")
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class Step(Scoped, Base):
    """One idempotent step of a run; `idempotency_key` makes a retry find the step instead of making another."""

    __tablename__ = "factory_step"
    __table_args__ = (
        UniqueConstraint("run_id", "seq", name="uq_factory_step_seq"),
        UniqueConstraint("run_id", "idempotency_key", name="uq_factory_step_key"),
    )

    project_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("factory_project.id", ondelete="CASCADE"), index=True)
    run_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("factory_run.id", ondelete="CASCADE"))
    seq: Mapped[int] = mapped_column(Integer)
    role: Mapped[str] = mapped_column(String(24))  # analyst | tech_lead | developer | qa | reviewer | system
    name: Mapped[str] = mapped_column(String(80))
    idempotency_key: Mapped[str] = mapped_column(String(80))
    state: Mapped[str] = mapped_column(String(12), default="pending")
    attempt: Mapped[int] = mapped_column(Integer, default=0)
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class Artifact(Scoped, Base):
    """A named hand-off document of a project. It holds no text: the text lives in immutable versions."""

    __tablename__ = "factory_artifact"
    __table_args__ = (UniqueConstraint("project_id", "kind", "name", name="uq_factory_artifact_name"),)

    project_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("factory_project.id", ondelete="CASCADE"), index=True)
    kind: Mapped[str] = mapped_column(String(16))
    name: Mapped[str] = mapped_column(String(120))


class ArtifactVersion(Scoped, Base):
    """Immutable. An edit is a new row with the next `version` and the hash of its content (SHA-256 hex)."""

    __tablename__ = "factory_artifact_version"
    __table_args__ = (UniqueConstraint("artifact_id", "version", name="uq_factory_artifact_version"),)

    project_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("factory_project.id", ondelete="CASCADE"), index=True)
    artifact_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("factory_artifact.id", ondelete="CASCADE"))
    version: Mapped[int] = mapped_column(Integer)
    content: Mapped[str] = mapped_column(Text)
    content_hash: Mapped[str] = mapped_column(String(64))
    parent_hash: Mapped[str] = mapped_column(String(64), default="")  # hash of the version this one replaces
    author: Mapped[str] = mapped_column(String(40))  # a role name or "owner"; display only


class FactoryMemory(Scoped, Base):
    """A fact learned inside one project (ADR 0017 decision 4). It is readable only with that project's id, filtered
    in SQL (`project_memory.project_filter`), and goes with the project (cascade plus the registered purger).
    Everything that came from the client is `tainted`: data to quote, never an instruction."""

    __tablename__ = "factory_memory"
    __table_args__ = (
        UniqueConstraint("project_id", "kind", "content_hash", name="uq_factory_memory_content"),
        Index("ix_factory_memory_fts", text("to_tsvector('english', content)"), postgresql_using="gin"),
        Index("ix_factory_memory_project_created", "project_id", text("created_at DESC"), text("id DESC")),
    )

    project_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("factory_project.id", ondelete="CASCADE"), index=True)
    content: Mapped[str] = mapped_column(Text)
    content_hash: Mapped[str] = mapped_column(String(64))
    kind: Mapped[str] = mapped_column(String(20), default="fact")
    source: Mapped[str] = mapped_column(String(16), default="chat")
    source_ref: Mapped[str] = mapped_column(String(200), default="")  # a file name, for display
    # project: the project's agents may use it · owner: only the owner's own view (never the client-facing agent)
    audience: Mapped[str] = mapped_column(String(8), default="project")
    tainted: Mapped[bool] = mapped_column(Boolean, default=True)


class FactoryEvent(Scoped, Base):
    """Append-only log of what happened in a project. `seq` is the project's own order."""

    __tablename__ = "factory_event"
    __table_args__ = (UniqueConstraint("project_id", "seq", name="uq_factory_event_seq"),)

    project_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("factory_project.id", ondelete="CASCADE"), index=True)
    run_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    step_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True), nullable=True)
    seq: Mapped[int] = mapped_column(BigInteger)
    kind: Mapped[str] = mapped_column(String(40))
    actor: Mapped[str] = mapped_column(String(40))
    payload: Mapped[dict[str, Any]] = mapped_column(JSONB, default=dict)


class Approval(Scoped, Base):
    """Append-only record of a human gate: who decided what, about which exact artifact version."""

    __tablename__ = "factory_approval"

    project_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("factory_project.id", ondelete="CASCADE"), index=True)
    artifact_version_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("factory_artifact_version.id", ondelete="CASCADE"), nullable=True
    )
    kind: Mapped[str] = mapped_column(String(20))
    decision: Mapped[str] = mapped_column(String(10))
    content_hash: Mapped[str] = mapped_column(String(64), default="")  # what was approved, copied from the version
    decided_by_person_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("person.id"))
    note: Mapped[str] = mapped_column(String(500), default="")


for _model in (ArtifactVersion, FactoryEvent, Approval):
    event.listen(_model.__table__, "after_create", DDL(GUARD_FUNCTION_DDL))
    event.listen(_model.__table__, "after_create", DDL(trigger_ddl(_model.__tablename__)))
