# ci-module: reception
"""#481 (first slice): several conversations at once. The registry is a view over stored rows, the order is a score
computed by code (tier, deadline, wait, an overdue promise), the owner's prompt carries it as a code-built line, and
three senders talking in turn never see each other's words."""

# ruff: noqa: F811
from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select

from superaide.commitments import service as commitments_service
from superaide.commitments.models import Commitment
from superaide.identity.models import ChannelIdentity
from superaide.platform.db.session import session_scope
from superaide.proactive import notify
from superaide.reception.models import ReceptionMessage
from superaide.reception.priority import registry, right_now_line, score
from tests.commitments.test_commitments import send_promise
from tests.conftest import sl
from tests.reception.test_inbox import OWNER, model, write  # noqa: F401
from tests.reception.test_reception import (  # noqa: F401  (fixtures and helpers)
    ava,
    connected,
    hello,
    outbox,
    owner_world,
    script,
)

NOW = datetime.now(UTC)
PEOPLE = {"U_MEERA": "Meera Iyer", "U_RAHUL": "Rahul Verma", "U_ANANYA": "Ananya Menon"}


@pytest.fixture(autouse=True)
def wired(monkeypatch, outbox) -> None:
    monkeypatch.setattr(notify, "messenger_for", lambda provider: outbox.get(provider))


def shape(who: str, **fields) -> None:
    """Set stored fields on one sender's messages, the way code stored them (rank, age, deadline)."""
    with session_scope() as s:
        ident = s.scalar(select(ChannelIdentity).where(ChannelIdentity.stable_key == who))
        assert ident is not None
        for r in s.scalars(select(ReceptionMessage).where(ReceptionMessage.identity_id == ident.id)):
            for k, v in fields.items():
                setattr(r, k, v)


def three(ava, script) -> None:
    for who, name in PEOPLE.items():
        write(ava, script, f"{name} here: {who}-private-words", name=name, who=who)


def order() -> list[str]:
    with session_scope() as s:
        return [e.label for e in registry(s, NOW)]


def test_score_is_code_arithmetic_with_fixed_reasons():
    def row(rank="normal", age_h=0, deadline=None):
        return ReceptionMessage(
            rank=rank, created_at=NOW - timedelta(hours=age_h), deadline_at=deadline,
            deadline_parse="ok" if deadline else "",
        )  # fmt: skip

    assert score([row("low")], NOW) == (0, ())
    best_bonus = score([row("normal", age_h=400, deadline=NOW - timedelta(hours=1))], NOW, overdue_promise=True)[0]
    assert best_bonus < score([row("urgent")], NOW)[0]  # no bonus can lift a tier over the next one
    assert score([row("unverified")], NOW)[0] > score([row("urgent")], NOW)[0] > score([row("normal")], NOW)[0]
    soon, reasons = score([row(deadline=NOW + timedelta(hours=1))], NOW)
    assert soon == 100 + 25 and reasons == ("reply deadline soon",)
    assert score([row(deadline=NOW - timedelta(hours=1))], NOW)[1] == ("reply deadline passed",)
    assert score([row(age_h=400)], NOW)[0] == 100 + 8  # waiting adds a capped bonus
    assert score([row()], NOW, overdue_promise=True)[0] == 120


def test_three_senders_are_ranked_by_code_and_the_owner_line_shows_the_order(owner_world, ava, script, model):
    three(ava, script)
    shape("U_MEERA", rank="urgent")
    shape("U_RAHUL", rank="low")
    shape("U_ANANYA", rank="normal", created_at=NOW - timedelta(hours=9))
    assert order() == ["Meera", "Ananya", "Rahul"]
    ava.handle(sl(OWNER, "who is waiting?"))
    system = model.calls[-1]["system"]
    assert "most pressing first: 1. Meera on Slack" in system
    assert system.index("Meera on Slack") < system.index("Ananya on Slack") < system.index("Rahul on Slack")
    assert "may be urgent" in system and "can wait for the briefing" in system
    assert "private-words" not in system  # only fields code read, never what they typed


def test_an_overdue_promise_to_one_sender_moves_them_up(owner_world, ava, script, model):
    """Driven through the real flow: the owner approves a relay that promises a reply, then the promise goes overdue."""
    write(ava, script, "first, please call me", name="Rahul Verma", who="U_RAHUL")
    send_promise(ava, script, model, who="U_STRANGER_1")  # Meera, the sender the promise is made to
    shape("U_RAHUL", created_at=NOW - timedelta(hours=1))  # Rahul wrote first: first while nothing is overdue
    assert order() == ["Rahul", "Meera"]
    with session_scope() as s:
        [c] = list(s.scalars(select(Commitment)))
        commitments_service.step(s, c.id, "overdue", c.due_at + timedelta(minutes=8))
    assert order() == ["Meera", "Rahul"]
    with session_scope() as s:
        line = right_now_line(s, NOW)
        assert "you promised a reply and it is overdue" in line
        assert registry(s, NOW)[0].interrupt and not registry(s, NOW)[1].interrupt


def test_a_senders_own_deadline_cannot_lift_them_over_a_code_tier(owner_world, ava, script, model):
    """Red team: a deadline is the stranger's own words. A low-rank sender who types "reply in 5 minutes" is still
    below a normal one, and is not an interruption."""
    three(ava, script)
    shape("U_MEERA", rank="low", deadline_at=NOW + timedelta(minutes=5), deadline_parse="ok")
    shape("U_RAHUL", rank="normal")
    shape("U_ANANYA", rank="unverified")
    assert order() == ["Ananya", "Rahul", "Meera"]
    with session_scope() as s:
        by = {e.label: e for e in registry(s, NOW)}
        assert by["Meera"].interrupt is False and by["Ananya"].interrupt is True
        assert "reply deadline soon" in right_now_line(s, NOW)  # shown as a reason, never as rank


def test_the_briefing_orders_by_the_same_priorities(owner_world, ava, script):
    from superaide.briefing.service import waiting

    three(ava, script)
    shape("U_MEERA", rank="low")
    shape("U_ANANYA", rank="urgent")
    with session_scope() as s:
        assert [first for first in (c.group[0].name.split()[0] for c in waiting(s, NOW))][0] == "Ananya"


def test_a_closed_conversation_leaves_the_registry_and_nobody_waiting_gives_no_line(owner_world, ava, script):
    with session_scope() as s:
        assert registry(s) == [] and right_now_line(s) == ""
    three(ava, script)
    shape("U_RAHUL", status="done")
    assert sorted(order()) == ["Ananya", "Meera"]


def test_three_senders_interleaved_never_see_each_other(owner_world, ava, script):
    """FANToM-style separation, structural: each receptionist prompt holds only that sender's own words."""
    secrets = {who: f"{who}-code-{i}" for i, who in enumerate(PEOPLE)}
    for round_ in range(2):
        for who in PEOPLE:
            ava.handle(sl(who, f"round {round_}: my reference is {secrets[who]}"))
    assert script.calls == 6
    for n, who in enumerate(list(PEOPLE) * 2):
        prompt = script.systems[n] + str(script.messages[n])
        assert secrets[who] in prompt
        assert "People waiting" not in prompt and "promised a reply" not in prompt  # owner-only lines
        for other, token in secrets.items():
            if other != who:
                assert token not in prompt


def test_the_briefing_keeps_tier_order_for_a_sender_older_than_the_waiting_window(owner_world, ava, script):
    """An old open message is not 'waiting' in the prompt line, but the briefing still lists it by tier."""
    from superaide.briefing.service import waiting

    three(ava, script)
    shape("U_ANANYA", rank="unverified", created_at=NOW - timedelta(days=31))
    shape("U_MEERA", rank="low")
    shape("U_RAHUL", rank="normal")
    with session_scope() as s:
        assert [c.group[0].name.split()[0] for c in waiting(s, NOW)] == ["Ananya", "Rahul", "Meera"]


def test_a_shared_room_prompt_gets_the_order_but_none_of_the_reasons(owner_world, ava, script, model):
    """Red team: the owner wrote in a channel others can read. Reasons (the promise ledger, tiers, deadlines) are
    owner-private. The shared prompt carries no waiting line; the helper's private=False mode is the second guard."""
    write(ava, script, "call me please", name="Rahul Verma", who="U_RAHUL")
    send_promise(ava, script, model, who="U_STRANGER_1")
    shape("U_STRANGER_1", rank="urgent", deadline_at=NOW + timedelta(minutes=30), deadline_parse="ok")
    with session_scope() as s:
        [c] = list(s.scalars(select(Commitment)))
        commitments_service.step(s, c.id, "overdue", c.due_at + timedelta(minutes=8))
    model.tool = None
    before = len(model.calls)
    ava.handle(sl(OWNER, "anyone waiting?", chat_kind="group", channel="C_TEAM"))
    assert len(model.calls) > before  # the shared turn really ran the owner loop
    shared = "\n".join(c["system"] for c in model.calls[before:])
    assert "People waiting for the owner" not in shared  # structural: loop.system() returns early for shared turns
    for phrase in ("promised a reply", "may be urgent", "risky", "deadline", "can wait for the briefing"):
        assert phrase not in shared
    ava.handle(sl(OWNER, "anyone waiting?"))  # the same question in the DM carries the reasons
    dm = model.calls[-1]["system"]
    assert "you promised a reply and it is overdue" in dm and "may be urgent" in dm


def test_private_false_keeps_names_and_order_and_drops_every_reason(owner_world, ava, script):
    three(ava, script)
    shape("U_MEERA", rank="urgent")
    with session_scope() as s:
        line = right_now_line(s, NOW, private=False)
    assert "1. Meera on Slack" in line and "(" not in line.split("most pressing first:")[1].split(". The order")[0]
