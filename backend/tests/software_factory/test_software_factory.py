# ci-module: software_factory
"""#728 (ADR 0017): project, run, step, artifact, event and approval records. Versions are immutable and hashed, the
event log and approvals refuse UPDATE and DELETE, the per-project delete really deletes, and project A cannot read
project B (also under Row-Level Security)."""

from __future__ import annotations

import uuid
from collections.abc import Iterator

import pytest
from sqlalchemy import Connection, select, text
from sqlalchemy.exc import DBAPIError, IntegrityError
from sqlalchemy.orm import Session

from superaide.identity.models import Person
from superaide.platform.db import rls
from superaide.platform.db.models import AuditLog
from superaide.platform.db.session import get_engine, session_scope
from superaide.platform.tenancy.context import InstanceScope, use_instance
from superaide.software_factory import api
from superaide.software_factory.models import Approval, Artifact, ArtifactVersion, FactoryEvent, Project, Run, Step

A = InstanceScope(tenant_id=uuid.uuid4(), agent_id=uuid.uuid4())
B = InstanceScope(tenant_id=uuid.uuid4(), agent_id=uuid.uuid4())


def _owner(session: Session) -> Person:
    person = Person(display_name="Jordan Whitfield", relation="manager")
    session.add(person)
    session.flush()
    return person


@pytest.fixture
def world() -> Iterator[tuple[uuid.UUID, uuid.UUID]]:
    with session_scope() as s:
        owner = _owner(s)
        project = api.create_project(s, owner.id, "Invoice tracker", "internal tool")
        yield_ids = (owner.id, project.id)
    yield yield_ids


# --- artifact versions -----------------------------------------------------------------------------------


def test_an_edit_is_a_new_version_with_a_hash_and_the_old_one_stays(world):
    _, pid = world
    with session_scope() as s:
        v1 = api.save_artifact(s, pid, "requirements", "PRD", "R1: users can log in", "analyst")
        v2 = api.save_artifact(s, pid, "requirements", "PRD", "R1: users can log in\nR2: export", "analyst")
        assert (v1.version, v2.version) == (1, 2)
        assert v1.content_hash == api.content_hash("R1: users can log in") and len(v1.content_hash) == 64
        assert v2.parent_hash == v1.content_hash and v1.parent_hash == ""
        assert [v.content for v in api.versions(s, v1.artifact_id)] == [v1.content, v2.content]
        assert api.verify(v1) and api.verify(v2)


def test_saving_the_same_text_again_makes_no_new_version(world):
    _, pid = world
    with session_scope() as s:
        a = api.save_artifact(s, pid, "design", "Plan", "same", "tech_lead")
        b = api.save_artifact(s, pid, "design", "Plan", "same", "tech_lead")
        assert a.id == b.id
        assert len(api.versions(s, a.artifact_id)) == 1


def test_the_database_refuses_to_change_or_remove_a_version(world):
    _, pid = world
    with session_scope() as s:
        v = api.save_artifact(s, pid, "requirements", "PRD", "original", "analyst")
        vid = v.id
    with pytest.raises(DBAPIError, match="append-only"), session_scope() as s:
        s.execute(text("UPDATE factory_artifact_version SET content = 'edited' WHERE id = :i"), {"i": vid})
    with pytest.raises(DBAPIError, match="append-only"), session_scope() as s:
        s.execute(text("DELETE FROM factory_artifact_version WHERE id = :i"), {"i": vid})
    with pytest.raises(DBAPIError, match="append-only"), session_scope() as s:
        s.get(ArtifactVersion, vid).content = "edited through the ORM"  # type: ignore[union-attr]
    with session_scope() as s:
        row = s.get(ArtifactVersion, vid)
        assert row is not None and row.content == "original" and api.verify(row)


def test_a_tampered_hash_is_detected(world):
    _, pid = world
    with session_scope() as s:
        v = api.save_artifact(s, pid, "requirements", "PRD", "original", "analyst")
        v.content = "swapped"  # in memory only, never flushed
        assert not api.verify(v)
        s.expunge(v)


def test_a_version_number_cannot_repeat(world):
    _, pid = world
    with session_scope() as s:
        v = api.save_artifact(s, pid, "requirements", "PRD", "one", "analyst")
        artifact_id = v.artifact_id
    with pytest.raises(IntegrityError), session_scope() as s:
        s.add(
            ArtifactVersion(
                project_id=pid, artifact_id=artifact_id, version=1, content="two", content_hash="0" * 64, author="x"
            )
        )


def test_an_unknown_artifact_kind_is_refused(world):
    _, pid = world
    with session_scope() as s, pytest.raises(api.FactoryError):
        api.save_artifact(s, pid, "price", "Quote", "$1", "analyst")


# --- event log -------------------------------------------------------------------------------------------


def test_events_are_numbered_per_project_and_refuse_update_and_delete(world):
    owner, pid = world
    with session_scope() as s:
        other = api.create_project(s, owner, "Second project")
        api.record_event(s, pid, "note", actor="system", detail="x")
        seqs = [e.seq for e in api.events(s, pid)]
        assert seqs == list(range(1, len(seqs) + 1)) and len(seqs) == 2  # project_created, note
        assert [e.seq for e in api.events(s, other.id)] == [1]
        eid = api.events(s, pid)[0].id
    with pytest.raises(DBAPIError, match="append-only"), session_scope() as s:
        s.execute(text("UPDATE factory_event SET kind = 'forged' WHERE id = :i"), {"i": eid})
    with pytest.raises(DBAPIError, match="append-only"), session_scope() as s:
        s.execute(text("DELETE FROM factory_event WHERE id = :i"), {"i": eid})
    with pytest.raises(DBAPIError, match="append-only"), session_scope() as s:
        s.execute(text("DELETE FROM factory_event WHERE project_id = :p"), {"p": pid})  # all of them
    with session_scope() as s:
        assert s.get(FactoryEvent, eid).kind == "project_created"  # type: ignore[union-attr]


def test_an_event_for_an_unknown_project_is_refused():
    with session_scope() as s, pytest.raises(api.FactoryError):
        api.record_event(s, uuid.uuid4(), "note", actor="system")


# --- approvals -------------------------------------------------------------------------------------------


def test_an_approval_names_the_exact_text_and_cannot_be_rewritten(world):
    owner, pid = world
    with session_scope() as s:
        v1 = api.save_artifact(s, pid, "requirements", "PRD", "baseline", "analyst")
        ok = api.record_approval(s, pid, "prd_baseline", "approved", owner, v1, note="looks right")
        v2 = api.save_artifact(s, pid, "requirements", "PRD", "baseline plus a surprise", "analyst")
        assert ok.content_hash == v1.content_hash != v2.content_hash
        aid = ok.id
    with pytest.raises(DBAPIError, match="append-only"), session_scope() as s:
        s.execute(text("UPDATE factory_approval SET decision = 'rejected' WHERE id = :i"), {"i": aid})
    with pytest.raises(DBAPIError, match="append-only"), session_scope() as s:
        s.execute(text("DELETE FROM factory_approval WHERE id = :i"), {"i": aid})


def test_an_approval_of_another_projects_version_or_a_bad_kind_is_refused(world):
    owner, pid = world
    with session_scope() as s:
        other = api.create_project(s, owner, "Other")
        theirs = api.save_artifact(s, other.id, "requirements", "PRD", "theirs", "analyst")
        with pytest.raises(api.FactoryError):
            api.record_approval(s, pid, "prd_baseline", "approved", owner, theirs)
        with pytest.raises(api.FactoryError):
            api.record_approval(s, pid, "free_text_gate", "approved", owner)
        with pytest.raises(api.FactoryError):
            api.record_approval(s, pid, "deploy", "maybe", owner)


# --- runs and steps --------------------------------------------------------------------------------------


def test_a_step_is_found_again_by_its_idempotency_key(world):
    _, pid = world
    with session_scope() as s:
        run = api.start_run(s, pid, "prd")
        one = api.add_step(s, run, "analyst", "interview", "k1")
        again = api.add_step(s, run, "analyst", "interview", "k1")
        two = api.add_step(s, run, "analyst", "draft", "k2")
        assert one.id == again.id and (one.seq, two.seq) == (1, 2)
        api.finish_step(s, one, "succeeded")
        with pytest.raises(api.FactoryError):
            api.finish_step(s, two, "running")
        kinds = [e.kind for e in api.events(s, pid)]
        assert kinds == ["project_created", "run_started", "step_succeeded"]


# --- per-project delete ----------------------------------------------------------------------------------


def _count(s: Session, model: type, pid: uuid.UUID) -> int:
    return len(list(s.scalars(select(model).where(model.project_id == pid))))  # type: ignore[attr-defined]


def test_deleting_a_project_removes_everything_it_holds_and_nothing_else(world):
    owner, pid = world
    with session_scope() as s:
        other = api.create_project(s, owner, "Keeper")
        api.save_artifact(s, other.id, "requirements", "PRD", "keep me", "analyst")
        keep = other.id
        v = api.save_artifact(s, pid, "requirements", "PRD", "erase me", "analyst")
        api.save_artifact(s, pid, "requirements", "PRD", "erase me v2", "analyst")
        api.record_approval(s, pid, "prd_baseline", "approved", owner, v)
        run = api.start_run(s, pid, "prd")
        api.add_step(s, run, "analyst", "interview", "k1")
        seen: list[uuid.UUID] = []
        api.PROJECT_PURGERS["project_memory"] = lambda _s, p: seen.append(p) or 3
        try:
            counts = api.delete_project(s, pid)
        finally:
            api.PROJECT_PURGERS.pop("project_memory")
        assert seen == [pid] and counts["project_memory"] == 3
        assert counts["factory_artifact_version"] == 2 and counts["factory_approval"] == 1
    with session_scope() as s:
        for model in (Run, Step, Artifact, ArtifactVersion, Approval, FactoryEvent):
            assert _count(s, model, pid) == 0, model.__tablename__
        assert s.get(Project, pid) is None
        assert _count(s, ArtifactVersion, keep) == 1 and _count(s, FactoryEvent, keep) >= 2
        audit_row = s.scalar(select(AuditLog).where(AuditLog.action == "factory_project_deleted"))
        assert audit_row is not None and "erase me" not in str(audit_row.detail)


def test_deleting_an_unknown_project_is_refused():
    with session_scope() as s, pytest.raises(api.FactoryError):
        api.delete_project(s, uuid.uuid4())


def test_deleting_the_project_does_not_unlock_other_projects_events(world):
    owner, pid = world
    with session_scope() as s:
        other = api.create_project(s, owner, "Keeper")
        keep = other.id
    with pytest.raises(DBAPIError, match="append-only"), session_scope() as s:
        s.execute(text("DELETE FROM factory_event WHERE project_id = :p"), {"p": keep})


# --- isolation (red team) ----------------------------------------------------------------------------------


def test_project_a_cannot_see_project_b_through_the_service(world):
    owner, pid = world
    with session_scope() as s:
        api.save_artifact(s, pid, "requirements", "PRD", "A's secret requirement", "analyst")
    with use_instance(B), session_scope() as s:
        assert api.get_project(s, pid) is None
        assert api.list_projects(s) == []
        assert list(s.scalars(select(ArtifactVersion))) == []
        assert api.events(s, pid) == []
        with pytest.raises(api.FactoryError):
            api.save_artifact(s, pid, "requirements", "PRD", "injected", "analyst")
        with pytest.raises(api.FactoryError):
            api.delete_project(s, pid)
    with session_scope() as s:
        assert api.get_project(s, pid) is not None


@pytest.fixture
def probe() -> Iterator[Connection]:
    """One transaction, policies on, rows of two instances, then acting as a plain role (see tenancy/test_rls.py)."""
    with get_engine().connect() as conn:
        tx = conn.begin()
        try:
            rls.enable(conn)
            role = f"rls_probe_{uuid.uuid4().hex[:8]}"
            conn.execute(text(f"CREATE ROLE {role} NOLOGIN NOSUPERUSER NOBYPASSRLS"))
            conn.execute(text(f"GRANT USAGE ON SCHEMA public TO {role}"))
            conn.execute(text(f"GRANT SELECT, INSERT, UPDATE, DELETE ON ALL TABLES IN SCHEMA public TO {role}"))
            with Session(bind=conn, join_transaction_mode="create_savepoint") as s:
                for scope, label in ((A, "A"), (B, "B")):
                    with use_instance(scope):
                        owner = _owner(s)
                        project = api.create_project(s, owner.id, f"Project {label}")
                        api.save_artifact(s, project.id, "requirements", "PRD", f"{label} text", "analyst")
                s.commit()
            conn.execute(text(f"SET LOCAL ROLE {role}"))
            yield conn
        finally:
            tx.rollback()


TABLES = ("factory_project", "factory_artifact", "factory_artifact_version", "factory_event")


def _as(conn: Connection, scope: InstanceScope | None) -> None:
    agent, tenant = (str(scope.agent_id), str(scope.tenant_id)) if scope else ("", "")
    conn.execute(text(rls.set_scope_sql()), {"agent": agent, "tenant": tenant})


def test_row_level_security_keeps_project_a_rows_from_project_b(probe):
    for scope in (A, B):
        _as(probe, scope)
        for table in TABLES:
            seen = set(probe.scalars(text(f"SELECT DISTINCT agent_id FROM {table}")))
            assert seen == {scope.agent_id}, table
    _as(probe, None)
    for table in TABLES:
        assert probe.scalar(text(f"SELECT count(*) FROM {table}")) == 0, table


def test_row_level_security_blocks_writing_into_another_instances_project(probe):
    _as(probe, A)
    _as(probe, B)
    b_project = probe.scalar(text("SELECT id FROM factory_project"))
    _as(probe, A)
    with pytest.raises(DBAPIError, match="row-level security"), probe.begin_nested():
        probe.execute(
            text(
                "INSERT INTO factory_event "
                "(id, tenant_id, agent_id, created_at, project_id, seq, kind, actor, payload) "
                "VALUES (gen_random_uuid(), :t, :a, now(), :p, 99, 'smuggled', 'x', '{}')"
            ),
            {"t": B.tenant_id, "a": B.agent_id, "p": b_project},
        )
    assert probe.execute(text("DELETE FROM factory_project WHERE id = :p"), {"p": b_project}).rowcount == 0
