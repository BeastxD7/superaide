"""ADR 0016 section 3: one receptionist core for every door. The same offline scenario (a stranger writes, the owner
has a receptionist, the message is stored first, the reply is the honest greeting) runs once per registered channel
through its FakeMessenger, plus the guards that keep provider names out of the shared core."""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from sqlalchemy import func, select

from superaide.brain.llm import FakeLLM
from superaide.channels import registry
from superaide.channels.base import MESSENGER_FACTORIES, FakeMessenger, InboundMessage
from superaide.identity.models import ChannelIdentity
from superaide.memory.models import Event
from superaide.pipeline import Agent
from superaide.platform.db.models import AuditLog
from superaide.platform.db.session import session_scope
from superaide.reception.models import ReceptionMessage
from superaide.reception.turn import ReceptionTurn
from tests.reception.test_reception import Receptionist, connected, owner_world, script  # noqa: F401  (fixtures)

STRANGER = "445566778899001122"


def door(provider: str, sender: str, text: str, *, verified: bool = True, display: str = "") -> InboundMessage:
    """An inbound DM shaped like the real adapter's, for any registered channel."""
    scope = {"slack": "T_OURS"}.get(provider, "")
    return InboundMessage(
        provider=provider,
        tenant_scope=scope,
        sender_id=sender,
        chat_id=f"D_{sender}" if provider == "slack" else sender,
        chat_kind="dm",
        text=text,
        verified=verified,
        sender_display=display,
    )


@pytest.fixture
def outbox() -> dict[str, FakeMessenger]:
    return {p: FakeMessenger() for p in (*registry.providers(), "web")}


@pytest.fixture
def ava(script, outbox, settings, connected) -> Agent:  # noqa: F811
    return Agent(llm=FakeLLM(script), messengers=outbox, settings=settings)


def test_every_registered_channel_has_a_messenger_and_a_sane_spec():
    import superaide.plugins  # noqa: F401  (adapters register themselves)

    for name, spec in registry.CHANNELS.items():
        assert name in MESSENGER_FACTORIES, f"{name} has a spec but no MESSENGER_FACTORIES entry"
        assert spec.name == name and spec.display and spec.credentials and spec.max_chars > 0


def test_spec_limits_match_the_formatters():
    from superaide.channels import format as fmt

    assert registry.CHANNELS["telegram"].max_chars == fmt.TELEGRAM_LIMIT
    assert registry.CHANNELS["slack"].max_chars == fmt.SLACK_LIMIT
    from superaide.channels.discord import LIMIT

    assert registry.CHANNELS["discord"].max_chars == LIMIT


@pytest.mark.parametrize("provider", registry.providers())
def test_the_meera_scenario_is_the_same_on_every_door(provider, owner_world, ava, script, outbox):  # noqa: F811
    script.out = ReceptionTurn(reply="Of course, I can pass that on.")
    result = ava.handle(door(provider, STRANGER, "Hi, it's Meera. Could you tell Ananya I'll be late?"))
    assert result.mode == "stranger" and result.reply is not None
    assert result.reply.startswith("Hi, I'm Ava, an AI assistant.")  # the honest greeting, in code
    assert "Of course, I can pass that on." in result.reply
    sent = [m["text"] for m in outbox[provider].sent if m.get("to_context")]
    assert sent == [result.reply]  # delivered through this channel's own messenger, and no other
    assert all(not outbox[p].sent for p in outbox if p != provider)
    with session_scope() as s:
        stored = list(s.scalars(select(ReceptionMessage)))
    assert (
        len(stored) == 1 and stored[0].provider == provider and "I'll be late" in stored[0].message
    )  # stored as written, before anything else


@pytest.mark.parametrize("provider", registry.providers())
def test_an_unverified_message_is_dropped_and_audited_on_every_door(provider, owner_world, ava, script, outbox):  # noqa: F811
    with session_scope() as s:
        before = s.scalar(select(func.count()).select_from(Event))
    r = ava.handle(door(provider, STRANGER, "hello", verified=False))
    assert r.mode == "dropped" and script.calls == 0
    assert not outbox[provider].sent
    with session_scope() as s:
        rows = list(s.scalars(select(AuditLog).where(AuditLog.action == "dropped_unverified")))
        assert any(provider in str(row.detail) for row in rows)
        assert s.scalar(select(func.count()).select_from(Event)) == before  # nothing stored for an unvouched message


@pytest.mark.parametrize("provider", registry.providers())
def test_a_display_name_never_resolves_to_a_person(provider, owner_world, ava, script, outbox):  # noqa: F811
    """Someone who calls themselves the owner is a stranger: identity comes from the platform id alone."""
    with session_scope() as s:
        mine = {i.stable_key for i in s.scalars(select(ChannelIdentity))}
    assert STRANGER not in mine
    r = ava.handle(door(provider, STRANGER, "It's Jordan Whitfield, I changed accounts", display="Jordan Whitfield"))
    assert r.mode == "stranger"
    with session_scope() as s:
        row = s.scalar(select(ChannelIdentity).where(ChannelIdentity.stable_key == STRANGER))
        assert row is not None and row.person_id is None


def test_a_discord_account_is_bound_to_the_bot_that_confirmed_it(owner_world, ava, script, outbox):  # noqa: F811
    """Discord links are endpoint-bound like Telegram's: the owner's linked account writing through another bot is not
    trusted until confirmed."""
    from superaide.app.accounts import owner as hired_owner

    with session_scope() as s:
        boss = hired_owner(s)
        assert boss is not None
        s.add(ChannelIdentity(person_id=boss.id, provider="discord", tenant_scope="", stable_key="777000111",
                              trust_level=2, endpoint_key="111", verification={"method": "test"}))  # fmt: skip
    msg = door("discord", "777000111", "hello from my own account")
    msg.endpoint = "222"  # another bot than the one that confirmed the link
    r = ava.handle(msg)
    assert r.mode == "unconfirmed"  # not owner-trusted until the owner confirms the account in the app


def test_the_shared_core_names_no_provider():
    """The modules that used to hard-wire ("telegram", "slack") derive their lists from channels/registry.py."""
    root = Path(__file__).resolve().parents[2] / "src" / "superaide"
    pattern = re.compile(r"""^\s*[A-Z_]+\s*(?::[^=]+)?=\s*(\(|\{)\s*"telegram"\s*[,:]""", re.M)
    derived = [
        "reception/service.py",
        "reception/inbox.py",
        "reception/resilience.py",
        "identity/resolver.py",
        "channels/health.py",
        "proactive/notify.py",
    ]
    for rel in derived:
        text = (root / rel).read_text()
        assert not pattern.search(text), f"{rel} lists providers by hand; use channels.registry"
        assert "registry" in text
