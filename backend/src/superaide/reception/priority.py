"""The conversation registry and its priorities (#481): who is waiting, in what order, decided by code.

Ava talks to many people at once (strangers on Telegram and Slack, the owner on several channels). Each stranger is
one conversation, found by their immutable platform identity (`reception_message.identity_id`); nothing here mixes
two of them, and nothing here reads what a stranger typed beyond a first name cut to letters. The order the owner
sees is a score computed from fields code stored: the tier code gave the message (risky, urgent, normal, low), a
deadline the sender gave and code parsed, how long they have waited, and whether a promise the owner made to them is
overdue (`commitment`). The model never ranks, never picks whom to interrupt the owner about and never sees a score.

This slice is read-only and builds no table: the registry is a view over the rows that already exist (the first
slice of #481; summaries and queues are follow-ups)."""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

from sqlalchemy.orm import Session

from superaide.reception.inbox import CHANNEL, _people, _rows, _waited, first_name
from superaide.reception.models import ReceptionMessage

# Tier dominates: every bonus below adds up to less than 100, so no bonus lifts a sender over the next tier.
TIER_POINTS = {
    "unverified": 300,
    "urgent": 200,
    "normal": 100,
    "low": 0,
}
DEADLINE_SOON = timedelta(hours=2)
DEADLINE_TODAY = timedelta(hours=24)
POINTS_DEADLINE_SOON = 25  # a deadline is the sender's claim: it only orders senders inside one tier
POINTS_DEADLINE_TODAY = 10
POINTS_OVERDUE_PROMISE = 20
POINTS_PER_WAIT_STEP = 1  # one point per 4 hours waited, up to MAX_WAIT_POINTS
WAIT_STEP = timedelta(hours=4)
MAX_WAIT_POINTS = 8
INTERRUPT_TIERS = ("unverified", "urgent")  # code-assigned tiers worth telling the owner now; the rest wait
MAX_SHOWN = 5
PROMISE_REASON = "you promised a reply and it is overdue"  # ledger data: owner-private, never in a shared room


@dataclass(frozen=True)
class Entry:
    """One open conversation with one sender, with its code-computed priority."""

    identity_id: uuid.UUID
    provider: str
    label: str  # first name (letters only, their own claim) or "someone who gave no name"
    messages: int
    waiting_since: datetime
    score: int
    interrupt: bool  # worth telling the owner now (code tier or the owner's own overdue promise), never a typed claim
    reasons: tuple[str, ...] = field(default_factory=tuple)


def top_rank(group: list[ReceptionMessage]) -> str:
    return max((r.rank for r in group), key=lambda x: TIER_POINTS.get(x, 100))


def score(
    group: list[ReceptionMessage], now: datetime, *, overdue_promise: bool = False
) -> tuple[int, tuple[str, ...]]:
    """(points, reasons) for one sender's open messages. Reasons are fixed phrases written here, never typed text."""
    reasons: list[str] = []
    rank = top_rank(group)
    points = TIER_POINTS.get(rank, 100)
    if rank == "unverified":
        reasons.append("asks for something risky")
    elif rank == "urgent":
        reasons.append("may be urgent")
    due = [r.deadline_at for r in group if r.deadline_parse == "ok" and r.deadline_at]
    if due:
        left = min(due) - now
        if left <= DEADLINE_SOON:
            points += POINTS_DEADLINE_SOON
            reasons.append("reply deadline passed" if left <= timedelta(0) else "reply deadline soon")
        elif left <= DEADLINE_TODAY:
            points += POINTS_DEADLINE_TODAY
            reasons.append("reply deadline today")
    if overdue_promise:
        points += POINTS_OVERDUE_PROMISE
        reasons.append(PROMISE_REASON)
    waited = now - min(r.created_at for r in group)
    points += min(int(waited / WAIT_STEP) * POINTS_PER_WAIT_STEP, MAX_WAIT_POINTS)
    return points, tuple(reasons)


def rank_groups(session: Session, groups: list[list[ReceptionMessage]], now: datetime) -> list[Entry]:
    """One entry per sender group, most pressing first. Ties: the one who waited longest, then identity id, so the
    order is stable. The one ordering both the owner's prompt line and the briefing use."""
    from superaide.commitments.api import overdue_identities  # local: commitments imports reception

    late = overdue_identities(session, [g[0].identity_id for g in groups])
    out = []
    for g in groups:
        points, reasons = score(g, now, overdue_promise=g[0].identity_id in late)
        out.append(
            Entry(
                identity_id=g[0].identity_id,
                provider=g[0].provider,
                label=next((first_name(r) for r in g if first_name(r)), "") or "someone who gave no name",
                messages=len(g),
                waiting_since=min(r.created_at for r in g),
                score=points,
                interrupt=top_rank(g) in INTERRUPT_TIERS or g[0].identity_id in late,
                reasons=reasons,
            )
        )
    return sorted(out, key=lambda e: (-e.score, e.waiting_since, str(e.identity_id)))


def registry(session: Session, now: datetime | None = None) -> list[Entry]:
    """Open, recent conversations of people Ava does not know, most pressing first."""
    now = now or datetime.now(UTC)
    return rank_groups(session, _people(_rows(session, open_only=True, now=now, recent_only=True)), now)


def right_now_line(session: Session, now: datetime | None = None, *, private: bool = True) -> str:
    """The 'right now' block for the owner's turn: the top conversations in priority order, code-built from stored
    fields (a first name cut to letters, channel, wait, fixed reasons); "" when nobody is waiting."""
    now = now or datetime.now(UTC)
    entries = registry(session, now)
    if not entries:
        return ""
    shown = []
    for n, e in enumerate(entries[:MAX_SHOWN], start=1):
        notes = [r for r in e.reasons if private or r != PROMISE_REASON] + (
            [] if e.interrupt else ["can wait for the briefing"]
        )
        shown.append(
            f"{n}. {e.label} on {CHANNEL.get(e.provider, e.provider)}, waiting {_waited(e.waiting_since, now)}"
            + (f" ({'; '.join(notes)})" if notes else "")
        )
    more = f" and {len(entries) - MAX_SHOWN} more" if len(entries) > MAX_SHOWN else ""
    return (
        f"People waiting for the owner right now: {len(entries)} (people you don't know), most pressing first: "
        f"{'; '.join(shown)}{more}. The order was computed by code; say it as it is. "
        "Use the inbox tool for details; never tell the owner nobody is asking about them while this line is here."
    )
