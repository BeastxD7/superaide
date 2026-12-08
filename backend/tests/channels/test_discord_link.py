"""Linking a Discord account (ADR 0016): the generic claim flow works on the new door. The code goes to a channel the
person already trusts, never into the Discord chat, and the link is bound to the bot that confirmed it."""

from __future__ import annotations

import pytest
from sqlalchemy import select

from superaide.channels.base import FakeMessenger, InboundMessage
from superaide.identity.models import ChannelIdentity
from superaide.identity.trust import Trust
from superaide.platform.db.session import session_scope
from tests.conftest import codes_sent

ACCOUNT = "334455667788990011"
BOT_A, BOT_B = "100000000000000001", "100000000000000002"


@pytest.fixture
def outbox() -> dict[str, FakeMessenger]:
    return {p: FakeMessenger() for p in ("telegram", "slack", "discord", "web")}


def dm(text: str, bot: str = BOT_A) -> InboundMessage:
    return InboundMessage(provider="discord", tenant_scope="", sender_id=ACCOUNT, chat_id="5000", chat_kind="dm",
                          text=text, verified=True, endpoint=bot)  # fmt: skip


def test_a_discord_account_links_with_a_code_from_a_trusted_channel(agent, manager, outbox, model):
    first = agent.handle(dm("Hey, it's Jordan, I'm on Discord now"))
    assert first.mode == "stranger"
    codes = codes_sent(outbox["telegram"]) + codes_sent(outbox["slack"])
    assert len(codes) == 1  # to the manager's existing channels
    assert not any(codes[0] in m["text"] for m in outbox["discord"].sent)  # never into the Discord chat

    linked = agent.handle(dm(codes[0]))
    assert "Linked" in (linked.reply or "")
    with session_scope() as s:
        row = s.scalar(select(ChannelIdentity).where(ChannelIdentity.stable_key == ACCOUNT))
        assert row is not None and row.person_id == manager.id and row.trust_level == Trust.LINKED

    assert agent.handle(dm("draft me a post")).mode == "known"
    with session_scope() as s:
        row = s.scalar(select(ChannelIdentity).where(ChannelIdentity.stable_key == ACCOUNT))
        assert row is not None and row.endpoint_key == BOT_A  # bound to the bot it was first used through
    # The same account through another bot is not the owner until confirmed in the app.
    assert agent.handle(dm("draft me a post", bot=BOT_B)).mode == "unconfirmed"


def test_a_wrong_code_on_discord_does_not_link(agent, manager, outbox):
    agent.handle(dm("it's Jordan"))
    assert "Linked" not in (agent.handle(dm("000000")).reply or "")
    with session_scope() as s:
        row = s.scalar(select(ChannelIdentity).where(ChannelIdentity.stable_key == ACCOUNT))
        assert row is not None and row.person_id is None
