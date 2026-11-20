"""Stages 6-9 of the human-like task protocol (issue #330): decision, act, verify, follow up.

`taskplan` covers goal, context, route, ability and recommendation (the model proposes, `check_plan` decides).
This module is the rest of the loop and it is plain code: the state machine and the verify and follow-up
decisions never ask the model. It reads only what the app itself recorded: the owner's yes or no, the executor's
result string, the kind of action. Nothing the model or an outside sender wrote is read here.

    plan -> decision -> act -> verify -> follow_up -> done
                 \\-> declined            \\-> failed (handed back to the owner, no silent retry)

`verify` means the executor reported success. It is deliberately modest: "the app did it", not "the other person
read it". Whether anyone answered is what the follow-up (a commitment, #480) is for, and it only exists when
TASK_FOLLOW_UP_HOURS is above 0.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any, Literal

from sqlalchemy import select
from sqlalchemy.orm import Session

from superaide.approvals import quote
from superaide.approvals.models import Approval
from superaide.brain.taskplan import TaskPlan
from superaide.contracts.events import ApprovalDecided, bus
from superaide.platform.audit import audit

Stage = Literal["decision", "act", "verify", "follow_up", "done", "declined", "failed"]
TERMINAL: frozenset[str] = frozenset({"done", "declined", "failed"})

# The only legal moves. Anything else is a bug, so `advance` raises rather than quietly skipping a stage.
NEXT: dict[str, frozenset[str]] = {
    "decision": frozenset({"act", "declined"}),
    "act": frozenset({"verify", "failed"}),
    "verify": frozenset({"follow_up", "done"}),
    "follow_up": frozenset({"done"}),
    "done": frozenset(),
    "declined": frozenset(),
    "failed": frozenset(),
}

# Kinds that put a message in front of another person, so "did they answer?" is a real question.
EXPECTS_REPLY: frozenset[str] = frozenset({"gmail_send", "relay_message", "message_someone_else", "ask_reply"})


class IllegalMove(ValueError):
    pass


def advance(stage: str, to: str) -> str:
    if to not in NEXT.get(stage, frozenset()):
        raise IllegalMove(f"task protocol cannot go from {stage} to {to}")
    return to


def follow_up_after(kind: str, hours: int) -> timedelta | None:
    """How long to wait before asking whether anyone answered; None when the kind expects no reply."""
    if kind not in EXPECTS_REPLY or hours <= 0:
        return None
    return timedelta(hours=min(hours, 24 * 14))


def conclude(plan: TaskPlan, *, kind: str, approved: bool, result: str, follow_up_hours: int = 0) -> dict[str, Any]:
    """Walk the stages for a decided approval and return the record kept on it (`payload["task"]`).

    `follow_up_hours` is 0 when follow-ups are off. The record carries the stages passed, the final stage and, when
    one is due, `follow_up_in_hours`; creating the reminder is `schedule_follow_up`'s job.
    """
    stages = ["decision"]
    stage = "decision"
    if not approved:
        stage = advance(stage, "declined")
        return {"stage": stage, "stages": [*stages, stage], "goal": plan.goal}
    stage = advance(stage, "act")
    stages.append(stage)
    if quote.outcome_of(result) == "failed" or result.startswith("Prepared, not run"):
        stage = advance(stage, "failed")
        return {"stage": stage, "stages": [*stages, stage], "goal": plan.goal, "verified": False}
    stage = advance(stage, "verify")
    stages.append(stage)
    wait = follow_up_after(kind, follow_up_hours)
    stage = advance(stage, "follow_up" if wait else "done")
    stages.append(stage)
    out: dict[str, Any] = {"stage": stage, "stages": stages, "goal": plan.goal, "verified": True}
    if wait:
        out["follow_up_in_hours"] = int(wait.total_seconds() // 3600)
    return out


def schedule_follow_up(session: Session, approval: Approval, now: datetime | None = None) -> Any:
    """Book the follow-up as an Ava-owed commitment on the owner's ledger (#480), once per approval."""
    from superaide.commitments.models import Commitment
    from superaide.commitments.service import MAX_LABEL, MAX_TEXT, _schedule, plain
    from superaide.identity.models import Person

    task = (approval.payload or {}).get("task") or {}
    hours = task.get("follow_up_in_hours")
    if task.get("stage") != "follow_up" or not hours or approval.requested_by_person_id is None:
        return None
    existing = session.scalar(select(Commitment).where(Commitment.source_approval_id == approval.id))
    if existing is not None:
        return existing
    owner = session.get(Person, approval.requested_by_person_id)
    if owner is None:
        return None
    now = now or datetime.now(UTC)
    due = now + timedelta(hours=int(hours))
    goal = plain(str(task.get("goal") or ""), MAX_TEXT - 20)
    c = Commitment(
        owner_person_id=owner.id, debtor="ava", creditor_label=plain("", MAX_LABEL),
        text=f"Check for an answer: {goal}"[:MAX_TEXT], due_at=due, state="open", source="protocol",
        source_approval_id=approval.id,
    )  # fmt: skip
    session.add(c)
    session.flush()
    _schedule(session, c, now)
    audit(session, "commitments", "created", commitment_id=c.id, source="protocol", due_at=due.isoformat())
    return c


def finish(session: Session, approval: Approval, *, approved: bool, result: str) -> None:
    """Called once after an approval was decided and carried out. Never raises: a record or reminder that fails
    must not undo the decision."""
    import logging

    from superaide.platform.config import get_settings

    payload = dict(approval.payload or {})
    raw = payload.get("plan")
    if not raw or not get_settings().task_protocol_enabled:
        return
    try:
        plan = TaskPlan.model_validate(raw)
        cfg = get_settings()
        hours = max(0, cfg.task_follow_up_hours)
        payload["task"] = conclude(plan, kind=approval.kind, approved=approved, result=result, follow_up_hours=hours)
        approval.payload = payload
        audit(session, "policy", "task_concluded", approval_id=approval.id, stage=payload["task"]["stage"])
        with session.begin_nested():
            schedule_follow_up(session, approval)
    except Exception:
        logging.getLogger(__name__).warning("task protocol could not conclude an approval", exc_info=True)


def _on_decision(event: ApprovalDecided) -> None:
    approval = event.approval
    if approval.status == "pending":
        return
    finish(
        event.session, approval, approved=bool(event.approved), result=str((approval.payload or {}).get("result") or "")
    )


bus.subscribe(ApprovalDecided, _on_decision)  # policy.actions publishes it once an approval is decided
