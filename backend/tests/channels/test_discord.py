"""Discord door (ADR 0016): the adapter parses only a person's DM, trusts only the authenticated gateway, sends under
Discord's limits without pings, and a fake gateway drives it end to end. No real Discord: REST goes through
httpx.MockTransport and the gateway through a scripted fake WebSocket."""

from __future__ import annotations

import asyncio
import base64
import json
import threading
from types import SimpleNamespace
from typing import Any

import aiohttp
import httpx
import pytest

from superaide.channels import discord as dc
from superaide.channels import health
from superaide.channels.base import FakeMessenger, InboundMessage
from superaide.identity.models import ChannelIdentity
from superaide.identity.vault.check import CheckFailed, check_discord
from superaide.platform.db.session import session_scope
from superaide.platform.tenancy.context import use_instance
from tests.channels.test_channel_endpoints import A, instances  # noqa: F401  (an instance with its own tenant)

BOT = "123456789012345678"
TOKEN = base64.urlsafe_b64encode(BOT.encode()).decode().rstrip("=") + ".GxYzAb." + "k" * 27
PERSON = "223344556677889900"
DM = "998877665544332211"


def payload(**over: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "id": "111222333444555666",
        "channel_id": DM,
        "type": 0,
        "content": "Hello, is Ananya around?",
        "author": {"id": PERSON, "username": "meera.iyer", "global_name": "Meera Iyer", "bot": False},
        "attachments": [],
    }
    base.update(over)
    return base


# --- parsing ---------------------------------------------------------------------------------------------------


def test_a_direct_message_becomes_an_inbound_message_keyed_by_the_snowflake():
    msg = dc.parse_message(payload(), verified=True, bot=BOT)
    assert msg is not None
    assert (msg.provider, msg.sender_id, msg.chat_id, msg.chat_kind) == ("discord", PERSON, DM, "dm")
    assert msg.tenant_scope == "" and msg.endpoint == BOT and msg.verified is True
    assert msg.sender_display == "Meera Iyer" and msg.sender_username == "meera.iyer"
    assert msg.message_id == "111222333444555666" and msg.text == "Hello, is Ananya around?"
    assert "avatar" not in json.dumps(msg.raw)


@pytest.mark.parametrize(
    "change",
    [
        {"author": {"id": PERSON, "username": "a", "bot": True}},
        {"webhook_id": "5550001"},
        {"author": {"id": BOT, "username": "ava"}},  # our own echo
        {"guild_id": "42"},  # a server channel: v1 is DMs only
        {"type": 7},  # a join message
        {"content": "  "},
        {"author": {"id": "not-a-number", "username": "a"}},
        {"author": None},
        {"channel_id": "../x"},
    ],
    ids=["bot", "webhook", "own-echo", "guild", "system", "empty", "bad-id", "no-author", "bad-channel"],
)
def test_anything_but_a_persons_dm_is_ignored(change):
    assert dc.parse_message(payload(**change), verified=True, bot=BOT) is None


def test_an_attachment_is_noted_by_kind_only_and_never_fetched():
    msg = dc.parse_message(
        payload(content="", attachments=[{"id": "1", "filename": "../../etc/passwd", "url": "http://evil"}]),
        verified=True,
        bot=BOT,
    )
    assert msg is not None and msg.attachments == ["file"] and msg.file_refs == [] and msg.text == ""


def test_the_bot_id_is_read_from_the_token():
    assert dc.bot_id_of(TOKEN) == BOT
    assert dc.bot_id_of("garbage") == "" and dc.bot_id_of("!!!.a.b") == ""


# --- sending ---------------------------------------------------------------------------------------------------


class Api:
    """A scripted Discord REST API."""

    def __init__(self, statuses: list[int] | None = None) -> None:
        self.calls: list[tuple[str, str, dict[str, Any]]] = []
        self.statuses = list(statuses or [])

    def __call__(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content) if request.content else {}
        self.calls.append((request.method, request.url.path, body))
        assert request.headers["authorization"] == f"Bot {TOKEN}"
        status = self.statuses.pop(0) if self.statuses else 200
        if status == 429:
            return httpx.Response(429, json={"retry_after": 0.0})
        if status != 200:
            return httpx.Response(status, json={"message": "x"})
        if request.url.path.endswith("/users/@me/channels"):
            return httpx.Response(200, json={"id": DM})
        return httpx.Response(200, json={"id": f"m{len(self.calls)}"})


def messenger(api: Api) -> dc.DiscordMessenger:
    return dc.DiscordMessenger(TOKEN, httpx.Client(transport=httpx.MockTransport(api)))


def identity() -> ChannelIdentity:
    return ChannelIdentity(provider="discord", tenant_scope="", stable_key=PERSON)


def test_send_dm_opens_the_dm_then_posts_without_pings_or_embeds():
    api = Api()
    assert messenger(api).send_dm(identity(), "Hi @everyone, see https://example.com") is True
    assert [(m, p) for m, p, _ in api.calls] == [
        ("POST", "/api/v10/users/@me/channels"),
        ("POST", f"/api/v10/channels/{DM}/messages"),
    ]
    assert api.calls[0][2] == {"recipient_id": PERSON}
    sent = api.calls[1][2]
    assert sent["allowed_mentions"] == {"parse": []} and sent["flags"] == dc.SUPPRESS_EMBEDS


def test_a_long_reply_is_split_under_the_limit_never_cut():
    api = Api()
    paragraphs = "\n\n".join(f"Paragraph {i}: " + "word " * 120 for i in range(8))
    ctx = SimpleNamespace(external_id=DM)
    assert messenger(api).send_to_context(ctx, paragraphs)  # type: ignore[arg-type]
    parts = [b["content"] for _, p, b in api.calls if p.endswith("/messages")]
    assert len(parts) > 1 and all(len(p) <= dc.LIMIT for p in parts)
    assert "".join(parts).replace("\n", "").replace(" ", "") == paragraphs.replace("\n", "").replace(" ", "")


def test_a_rate_limit_is_waited_out_once(monkeypatch):
    monkeypatch.setattr(dc.time, "sleep", lambda s: None)
    api = Api([429, 200])
    assert messenger(api).send_to_context(SimpleNamespace(external_id=DM), "hi") is not False  # type: ignore[arg-type]
    assert len(api.calls) == 2


def test_a_blocked_dm_refuses_one_message_without_blaming_the_token():
    api = Api([403])
    assert messenger(api).send_to_context(SimpleNamespace(external_id=DM), "hi") is False  # type: ignore[arg-type]
    with session_scope() as s:
        assert health.get(s, "discord")["status"] == health.OK


@pytest.mark.parametrize(("status", "kind"), [(401, health.AUTH_FAILED), (503, health.UNREACHABLE)])
def test_a_rejected_token_or_an_outage_raises_and_is_recorded(status, kind):
    with pytest.raises(health.DeliveryFailed) as exc:
        messenger(Api([status])).send_to_context(SimpleNamespace(external_id=DM), "hi")  # type: ignore[arg-type]
    assert exc.value.kind == kind and exc.value.provider == "discord"
    with session_scope() as s:
        assert health.get(s, "discord")["status"] == kind
    assert TOKEN not in str(exc.value)


# --- the token check ---------------------------------------------------------------------------------------------


def checker(status: int = 200, body: dict[str, Any] | None = None) -> httpx.Client:
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/api/v10/users/@me" and request.headers["authorization"] == f"Bot {TOKEN}"
        return httpx.Response(status, json=body if body is not None else {"id": BOT, "username": "ava", "bot": True})

    return httpx.Client(transport=httpx.MockTransport(handler))


def test_check_discord_names_the_bot_and_keeps_the_token_out_of_the_meta():
    checked = check_discord(TOKEN, checker())
    assert checked.values == {"bot_token": TOKEN} and checked.meta == {"username": "ava", "bot_id": BOT}


@pytest.mark.parametrize(
    ("token", "client", "words"),
    [
        ("nope", None, "doesn't look like"),
        (TOKEN, checker(401), "didn't accept"),
        (TOKEN, checker(500), "error"),
        (TOKEN, checker(200, {"id": PERSON, "username": "x"}), "isn't a bot's"),
        (TOKEN, checker(200, {"ok": True}), "isn't a bot's"),
    ],
)
def test_check_discord_refuses_with_a_fixable_sentence(token, client, words):
    with pytest.raises(CheckFailed, match=words) as exc:
        check_discord(token, client)
    assert TOKEN not in str(exc.value)


# --- the gateway -------------------------------------------------------------------------------------------------


def text(frame: dict[str, Any]) -> SimpleNamespace:
    return SimpleNamespace(type=aiohttp.WSMsgType.TEXT, data=json.dumps(frame))


class FakeWs:
    def __init__(self, frames: list[Any], close_code: int | None = None) -> None:
        self.frames, self.sent, self.closed, self.close_code = list(frames), [], False, close_code

    async def receive(self) -> Any:
        if self.frames:
            return self.frames.pop(0)
        await asyncio.sleep(3600)

    async def send_str(self, data: str) -> None:
        self.sent.append(json.loads(data))

    async def close(self, code: int = 1000) -> None:
        self.closed = True


HELLO = {"op": 10, "d": {"heartbeat_interval": 60000}}
READY = {"op": 0, "t": "READY", "s": 1, "d": {"user": {"id": BOT}}}


def create(**over: Any) -> dict[str, Any]:
    return {"op": 0, "t": "MESSAGE_CREATE", "s": 2, "d": payload(**over)}


def run_gateway(sessions: list[FakeWs], handle) -> dc.DiscordGateway:
    queue = list(sessions)
    opened: list[FakeWs] = []

    async def connect(url: str) -> FakeWs:
        ws = queue.pop(0)
        opened.append(ws)
        return ws

    gw = dc.DiscordGateway(TOKEN, handle, connect=connect, pause=0.0)
    asyncio.run(asyncio.wait_for(gw.run(), 10))
    gw.opened = opened  # type: ignore[attr-defined]
    return gw


def close(code: int) -> SimpleNamespace:
    return SimpleNamespace(type=aiohttp.WSMsgType.CLOSE, data=code)


def test_the_gateway_identifies_asks_only_for_dm_intents_and_hands_on_verified_dms():
    got: list[InboundMessage] = []
    done = threading.Event()

    def handle(msg: InboundMessage) -> None:
        got.append(msg)
        done.set()

    ws = FakeWs(
        [
            text(HELLO),
            text(READY),
            text(create()),
            text(create(author={"id": PERSON, "username": "x", "bot": True})),  # a bot: ignored
            text(create(guild_id="1")),  # a server: ignored
            close(4004),
        ],
    )
    gw = run_gateway([ws], handle)
    assert done.wait(5)
    identify = next(f for f in ws.sent if f["op"] == 2)
    assert identify["d"]["intents"] == dc.DIRECT_MESSAGES == 4096 and identify["d"]["token"] == TOKEN
    assert len(got) == 1 and got[0].verified is True and got[0].endpoint == BOT and got[0].sender_id == PERSON
    assert ws.closed and gw.fatal.startswith("Discord rejected the bot token")


def test_a_refused_token_is_not_retried_and_is_recorded_for_the_owner():
    first, second = FakeWs([text(HELLO), close(4004)]), FakeWs([text(HELLO), text(READY)])
    gw = run_gateway([first, second], lambda m: None)
    assert gw.opened == [first]  # one connection only: retrying cannot help
    with session_scope() as s:
        state = health.get(s, "discord")
    assert state["status"] == health.AUTH_FAILED and "rejected the bot token" in state["last_error"]
    assert TOKEN not in state["last_error"]


def test_a_dropped_connection_is_reopened_and_ready_records_the_channel_ok():
    first = FakeWs([text(HELLO), text(READY), text({"op": 7})])
    second = FakeWs([text(HELLO), close(4014)])
    gw = run_gateway([first, second], lambda m: None)
    assert gw.opened == [first, second]  # op 7 (reconnect) opened a new session
    assert gw.fatal.startswith("Discord refused the bot's permissions")


def test_close_stops_the_listener_thread():
    ws = FakeWs([text(HELLO), text(READY)])  # then silence

    async def connect(url: str) -> FakeWs:
        return ws

    gw = dc.DiscordGateway(TOKEN, lambda m: None, connect=connect, pause=0.0)
    gw.connect()
    for _ in range(100):
        if ws.sent:
            break
        threading.Event().wait(0.05)
    assert gw.is_alive()
    gw.close()
    gw._thread.join(5)  # type: ignore[union-attr]
    assert not gw.is_alive() and ws.closed


def test_the_fake_messenger_stands_in_for_the_real_one():
    fake = FakeMessenger()
    fake.send_dm(identity(), "hi")
    assert fake.sent[0]["text"] == "hi"


def test_the_listener_thread_runs_in_the_instance_that_started_it(instances):  # noqa: F811
    """A thread does not inherit the caller's context: the gateway carries it over, so the channel's health is
    recorded for the owner whose bot it is, not for the default instance."""
    ws = FakeWs([text(HELLO), close(4004)])

    async def connect(url: str) -> FakeWs:
        return ws

    with use_instance(A):
        gw = dc.DiscordGateway(TOKEN, lambda m: None, connect=connect, pause=0.0)
        gw.connect()
    gw._thread.join(10)  # type: ignore[union-attr]
    with use_instance(A), session_scope() as s:
        assert health.get(s, "discord")["status"] == health.AUTH_FAILED
    with session_scope() as s:
        assert health.get(s, "discord")["status"] == health.OK  # the default instance is untouched
