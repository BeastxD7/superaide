"""Connecting Discord (ADR 0016) over HTTP: checked with Discord first, encrypted, masked, owner-only, registered as
the bot's endpoint, one Ava per bot, removed on disconnect. The service is an httpx MockTransport."""

from __future__ import annotations

import base64
import json
import uuid

import httpx
import pytest
from sqlalchemy import select

from superaide.app import connections
from superaide.identity.auth.models import IntegrationSecret
from superaide.identity.vault import store
from superaide.platform.db.models import AuditLog
from superaide.platform.db.session import session_scope
from superaide.platform.tenancy import endpoints
from superaide.platform.tenancy.context import InstanceScope, use_instance
from superaide.platform.tenancy.models import ChannelEndpoint
from tests.app.test_connections import master_key, owner  # noqa: F401  (fixtures)

BOT = "123456789012345678"
TOKEN = base64.urlsafe_b64encode(BOT.encode()).decode().rstrip("=") + ".GxYzAb." + "k" * 27


@pytest.fixture
def discord(monkeypatch) -> list[str]:
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(str(request.url))
        ok = request.headers.get("authorization") == f"Bot {TOKEN}"
        return httpx.Response(200 if ok else 401, json={"id": BOT, "username": "ava", "bot": True})

    monkeypatch.setattr(connections, "http_client", lambda: httpx.Client(transport=httpx.MockTransport(handler)))
    return seen


def test_connect_stores_it_encrypted_registers_the_bot_and_masks_it(owner, discord):  # noqa: F811
    r = owner.post("/app/connections/discord", json={"bot_token": TOKEN})
    assert r.status_code == 200, r.text
    service = r.json()["services"]["discord"]
    assert service["connected"] is True and service["meta"]["username"] == "ava"
    assert TOKEN not in r.text and TOKEN[10:-4] not in r.text and len(service["hints"]["bot_token"]) <= 13
    assert discord == ["https://discord.com/api/v10/users/@me"]
    with session_scope() as s:
        row = s.scalar(select(IntegrationSecret).where(IntegrationSecret.provider == "discord"))
        assert row is not None and TOKEN not in row.ciphertext
        assert endpoints.owner_of(s, "discord", BOT) is not None
        audit_text = json.dumps([a.detail for a in s.scalars(select(AuditLog))])
        assert TOKEN not in audit_text
    assert store.runtime_settings().discord_bot_token == TOKEN  # the listener and messenger are built from this


@pytest.mark.parametrize("token", ["short", "x" * 30, TOKEN + "/../x", TOKEN.replace(".", "-")])
def test_a_malformed_token_is_refused_and_never_echoed(owner, discord, token):  # noqa: F811
    r = owner.post("/app/connections/discord", json={"bot_token": token})
    assert r.status_code in (400, 422) and token not in r.text
    assert discord == []  # no network call for something that cannot be a token
    with session_scope() as s:
        assert s.scalar(select(IntegrationSecret).where(IntegrationSecret.provider == "discord")) is None


def test_a_token_discord_rejects_stores_nothing(owner, monkeypatch):  # noqa: F811
    monkeypatch.setattr(
        connections, "http_client", lambda: httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(401)))
    )
    r = owner.post("/app/connections/discord", json={"bot_token": TOKEN})
    assert r.status_code == 400 and "didn't accept" in r.json()["detail"] and TOKEN not in r.text
    with session_scope() as s:
        assert s.scalar(select(IntegrationSecret).where(IntegrationSecret.provider == "discord")) is None


def test_a_bot_that_serves_another_ava_is_refused(owner, discord):  # noqa: F811
    other = InstanceScope(tenant_id=uuid.uuid4(), agent_id=uuid.uuid4())
    with session_scope() as s:
        s.add(ChannelEndpoint(tenant_id=other.tenant_id, agent_id=other.agent_id, provider="discord",
                              kind="own_bot", external_key=BOT))  # fmt: skip
    r = owner.post("/app/connections/discord", json={"bot_token": TOKEN})
    assert r.status_code == 409 and "another Ava" in r.json()["detail"]
    with session_scope() as s:
        assert s.scalar(select(IntegrationSecret).where(IntegrationSecret.provider == "discord")) is None


def test_disconnect_removes_the_token_and_the_endpoint(owner, discord):  # noqa: F811
    owner.post("/app/connections/discord", json={"bot_token": TOKEN})
    r = owner.post("/app/connections/discord/disconnect")
    assert r.status_code == 200 and r.json()["services"]["discord"]["connected"] is False
    with session_scope() as s:
        assert endpoints.owner_of(s, "discord", BOT) is None
    assert owner.post("/app/connections/discord/disconnect").status_code == 200  # twice is fine


def test_the_guide_tells_the_owner_what_to_add(owner, discord):  # noqa: F811
    guide = owner.get("/app/connections").json()["guides"]["discord"]
    assert "discord.com/developers" in guide["url"] and any("Reset Token" in step for step in guide["steps"])


def test_a_test_message_needs_a_linked_discord_account(owner, discord):  # noqa: F811
    owner.post("/app/connections/discord", json={"bot_token": TOKEN})
    r = owner.post("/app/connections/discord/test-message")
    assert r.status_code == 409 and "Link your Discord account" in r.json()["detail"]


def test_sync_discord_registers_each_instances_bot_and_starts_it_in_that_instance(owner, discord):  # noqa: F811
    owner.post("/app/connections/discord", json={"bot_token": TOKEN})
    found = endpoints.sync_discord()
    assert list(found) == [TOKEN] and isinstance(next(iter(found.values())), InstanceScope)


def test_the_runner_runs_one_gateway_per_bot_and_stops_it(monkeypatch):
    from superaide.channels import discord as dc
    from superaide.channels import runner as runner_mod

    started: list[object] = []

    class Gw:
        def __init__(self, token, handle):
            self.token, self.closed = token, False
            started.append(self)

        def connect(self):
            pass

        def close(self):
            self.closed = True

    class Lock:
        def close(self):
            pass

    monkeypatch.setattr(dc, "gateway", lambda token, handle: Gw(token, handle))
    monkeypatch.setattr(runner_mod, "claim_listener", lambda key: Lock())
    run = runner_mod.ChannelRunner(lambda m: None)
    scope = InstanceScope(tenant_id=uuid.uuid4(), agent_id=uuid.uuid4())
    assert run.ensure_discord({TOKEN: scope}) == [BOT] and len(started) == 1
    assert run.ensure_discord({TOKEN: scope}) == [BOT] and len(started) == 1  # same bot: not started twice
    run.ensure_discord({})
    assert started[0].closed is True  # type: ignore[attr-defined]
    with use_instance(scope):
        pass
