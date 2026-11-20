# ci-module: brain
# ruff: noqa: F811
"""#330 stages 6-9: decision, act, verify, follow up. The state machine and every verdict are code; a follow-up is
booked on the commitments ledger (#480) only with TASK_FOLLOW_UP_HOURS above 0, once per approval."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select

from superaide.app.accounts import owner as hired_owner
from superaide.approvals.binding import seal
from superaide.approvals.models import Approval
from superaide.brain import taskflow
from superaide.brain.taskplan import TaskPlan
from superaide.commitments.models import Commitment
from superaide.platform.config import get_settings
from superaide.platform.db.session import session_scope
from superaide.policy import actions
from tests.reception.test_reception import ava, connected, owner_world, script  # noqa: F401

PLAN = {
    "goal": "Stop the Fernhost renewal before it is charged",
    "evidence": ["Fernhost mail of 3 Oct: renews 3 Nov"],
    "route": "Their support chat, read by a human agent",
    "ability_ok": True,
    "recommendation": "Send them this cancellation note today",
}
PLAN_OBJ = TaskPlan.model_validate(PLAN)


# --- the pure machine -----------------------------------------------------------------------------


def test_only_the_listed_moves_are_legal():
    assert taskflow.advance("decision", "act") == "act"
    for frm, to in [("decision", "verify"), ("act", "done"), ("verify", "act"), ("done", "act"), ("failed", "verify")]:
        with pytest.raises(taskflow.IllegalMove):
            taskflow.advance(frm, to)


def test_a_no_ends_at_declined_and_never_acts():
    t = taskflow.conclude(PLAN_OBJ, kind="gmail_send", approved=False, result="", follow_up_hours=48)
    assert t["stage"] == "declined" and "act" not in t["stages"] and "follow_up_in_hours" not in t


@pytest.mark.parametrize("result", ["Not sent: that conversation is gone.", "Approved, but this will not do anything.",
                                    "Held: too many sends.", "Prepared, not run: the odds are low."])  # fmt: skip
def test_a_result_that_did_not_happen_is_failed_not_verified(result):
    t = taskflow.conclude(PLAN_OBJ, kind="gmail_send", approved=True, result=result, follow_up_hours=48)
    assert t["stage"] == "failed" and t["verified"] is False and "follow_up_in_hours" not in t


def test_a_send_that_worked_is_verified_and_gets_a_follow_up_only_when_on():
    on = taskflow.conclude(
        PLAN_OBJ, kind="gmail_send", approved=True, result="Sent from your Gmail.", follow_up_hours=48
    )
    assert on["stages"] == ["decision", "act", "verify", "follow_up"] and on["follow_up_in_hours"] == 48
    off = taskflow.conclude(
        PLAN_OBJ, kind="gmail_send", approved=True, result="Sent from your Gmail.", follow_up_hours=0
    )
    assert off["stage"] == "done" and off["verified"] is True


def test_a_kind_that_expects_no_answer_is_done_after_verify():
    t = taskflow.conclude(PLAN_OBJ, kind="calendar_create_event", approved=True, result="Created.", follow_up_hours=48)
    assert t["stage"] == "done"


# --- through the real approval path ---------------------------------------------------------------


def approval(owner_id, kind="gmail_send", plan=True):
    with session_scope() as s:
        a = Approval(kind=kind, payload={"summary": "x", **({"plan": PLAN} if plan else {})},
                     requested_by_person_id=owner_id)  # fmt: skip
        seal(a)
        s.add(a)
        s.flush()
        return a.id


def decide(approval_id, approve=True):
    with session_scope() as s:
        a = s.get(Approval, approval_id)
        actions.resolve(s, a, approve=approve, decided_by="owner")
        return dict(a.payload)


@pytest.fixture
def executes(monkeypatch):
    monkeypatch.setattr(get_settings(), "task_protocol_enabled", True)
    monkeypatch.setitem(actions.EXECUTORS, "gmail_send", lambda s, a: "Sent from your Gmail.")


def commitments():
    with session_scope() as s:
        return s.scalars(select(Commitment)).all()


def test_follow_up_off_by_default_records_verify_but_books_nothing(owner_world, executes):
    assert get_settings().task_follow_up_hours == 0
    p = decide(approval(owner_world["owner_id"]))
    assert p["task"]["stage"] == "done" and p["task"]["verified"] is True
    assert commitments() == []


def test_follow_up_on_books_one_ava_commitment_once(owner_world, executes, monkeypatch):
    monkeypatch.setattr(get_settings(), "task_follow_up_hours", 24)
    aid = approval(owner_world["owner_id"])
    p = decide(aid)
    assert p["task"]["stage"] == "follow_up"
    with session_scope() as s:
        a = s.get(Approval, aid)
        again = taskflow.schedule_follow_up(s, a)  # the same approval twice: still one row
        assert again is not None
    rows = commitments()
    assert len(rows) == 1 and rows[0].debtor == "ava" and rows[0].source == "protocol"
    assert rows[0].text.startswith("Check for an answer: Stop the Fernhost")
    assert timedelta(hours=23) < rows[0].due_at - datetime.now(UTC) <= timedelta(hours=24)


def test_a_rejected_card_books_nothing_and_is_declined(owner_world, executes, monkeypatch):
    monkeypatch.setattr(get_settings(), "task_follow_up_hours", 48)
    p = decide(approval(owner_world["owner_id"]), approve=False)
    assert p["task"]["stage"] == "declined" and commitments() == []


def test_a_failed_send_books_no_follow_up(owner_world, monkeypatch):
    monkeypatch.setattr(get_settings(), "task_protocol_enabled", True)
    monkeypatch.setattr(get_settings(), "task_follow_up_hours", 48)
    monkeypatch.setitem(actions.EXECUTORS, "gmail_send", lambda s, a: "Not sent: Gmail refused it.")
    p = decide(approval(owner_world["owner_id"]))
    assert p["task"]["stage"] == "failed" and commitments() == []


def test_no_plan_or_protocol_off_leaves_the_approval_untouched(owner_world, executes, monkeypatch):
    assert "task" not in decide(approval(owner_world["owner_id"], plan=False))
    monkeypatch.setattr(get_settings(), "task_protocol_enabled", False)
    assert "task" not in decide(approval(owner_world["owner_id"]))


def test_a_malformed_plan_never_undoes_the_decision(owner_world, executes):
    with session_scope() as s:
        a = Approval(kind="gmail_send", payload={"summary": "x", "plan": {"goal": 1}},
                     requested_by_person_id=owner_world["owner_id"])  # fmt: skip
        seal(a)
        s.add(a)
        s.flush()
        aid = a.id
    p = decide(aid)
    assert p["result"] == "Sent from your Gmail." and "task" not in p
    with session_scope() as s:
        assert s.get(Approval, aid).status == "approved"
        assert hired_owner(s) is not None
