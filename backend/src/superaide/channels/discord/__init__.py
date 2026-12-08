"""Discord adapter: direct messages over the bot's gateway connection (ADR 0016).

Inbound: the bot holds one authenticated WebSocket to Discord's gateway. What arrives on it is proof of origin (Discord
accepted our bot token), so a message parsed from it is `verified`; anything parsed without that proof is dropped by the
pipeline. Only direct messages from a person count: server channels, bots, webhooks and our own echoes are ignored.
The sender is the author's snowflake (immutable); the username and display name are shown, never trusted.

Outbound: REST (`POST /channels/{id}/messages`), Ava's Markdown as it is (Discord renders it), split under the
2000-character limit, with mentions and link embeds switched off so nothing she repeats can ping a server or unfurl.

Gateway: https://discord.com/developers/docs/events/gateway
REST: https://discord.com/developers/docs/resources/message
"""

from __future__ import annotations

import asyncio
import base64
import binascii
import contextvars
import functools
import json
import logging
import random
import threading
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from typing import Any

import httpx

from superaide.channels import format as fmt
from superaide.channels import health
from superaide.channels.base import MESSENGER_FACTORIES, InboundMessage, Sources
from superaide.identity.models import ChannelIdentity
from superaide.memory.models import Context

log = logging.getLogger(__name__)

API = "https://discord.com/api/v10"
GATEWAY_URL = "wss://gateway.discord.gg/?v=10&encoding=json"
DIRECT_MESSAGES = 1 << 12  # the only intent we ask for: DMs arrive with their text without the privileged one
LIMIT = 2000
SUPPRESS_EMBEDS = 1 << 2
# Gateway close codes after which retrying cannot help: the token or the intents are refused.
FATAL_CLOSE = {
    4004: "Discord rejected the bot token",
    4010: "invalid shard",
    4011: "sharding required",
    4012: "invalid API version",
    4013: "invalid intents",
    4014: "Discord refused the bot's permissions",
}
AUTH_STATUSES = (401,)
MESSAGE_TYPES = (0, 19)  # a normal message and a reply; joins, pins, calls and the rest are not messages


def bot_id_of(token: str) -> str:
    """The bot's user id: the first dot-separated part of its token is that id in base64 (not secret on its own).
    "" when the token is not shaped like one."""
    head = token.split(".", 1)[0]
    try:
        raw = base64.urlsafe_b64decode(head + "=" * (-len(head) % 4)).decode("ascii")
    except binascii.Error, UnicodeDecodeError, ValueError:
        return ""
    return raw if raw.isdigit() else ""


def parse_message(payload: dict[str, Any], *, verified: bool, bot: str = "") -> InboundMessage | None:
    """A MESSAGE_CREATE event's data as an InboundMessage, or None when it is not a person's direct message."""
    author = payload.get("author")
    if not isinstance(author, dict) or not isinstance(author.get("id"), str) or not author["id"].isdigit():
        return None
    if author.get("bot") or payload.get("webhook_id") or author["id"] == bot:
        return None  # bots, webhooks and our own messages never start a conversation (no reply loops)
    if payload.get("guild_id") or payload.get("type", 0) not in MESSAGE_TYPES:
        return None  # a server channel (v1 is DMs only) or a system message
    channel, mid = payload.get("channel_id"), payload.get("id")
    if not isinstance(channel, str) or not channel.isdigit() or not isinstance(mid, str):
        return None
    text = payload.get("content")
    text = text if isinstance(text, str) else ""
    files = payload.get("attachments")
    attachments = ["file"] if isinstance(files, list) and files else []  # the kind only; nothing is downloaded
    if not text.strip() and not attachments:
        return None
    username = author.get("username")
    display = author.get("global_name") or username
    return InboundMessage(
        provider="discord",
        tenant_scope="",  # a Discord account has no workspace
        sender_id=author["id"],  # the snowflake; usernames and nicknames can be changed or copied
        chat_id=channel,
        chat_kind="dm",
        text=text,
        verified=verified,
        sender_display=display if isinstance(display, str) else "",
        sender_username=username if isinstance(username, str) else "",
        message_id=mid,
        endpoint=bot,
        attachments=attachments,
        raw={"id": mid, "channel_id": channel},  # not the whole payload: no avatar, banner or flags kept
    )


# --- sending -------------------------------------------------------------------------------------------------------


class DiscordWorking:
    """ "is typing..." in a DM until closed (Discord shows it for about ten seconds, so it is repeated)."""

    def __init__(self, messenger: DiscordMessenger, channel: str, interval: float = 8.0) -> None:
        self._stop = threading.Event()
        self._thread = threading.Thread(
            target=contextvars.copy_context().run, args=(self._run, messenger, channel, interval), daemon=True
        )
        self._thread.start()

    def _run(self, messenger: DiscordMessenger, channel: str, interval: float) -> None:
        while not self._stop.is_set():
            try:
                messenger._call("POST", f"/channels/{channel}/typing")
            except Exception:  # an indicator is never worth a failed reply
                return
            self._stop.wait(interval)

    def close(self) -> None:
        self._stop.set()


class DiscordMessenger:
    def __init__(self, token: str, client: httpx.Client | None = None) -> None:
        self._headers = {"Authorization": f"Bot {token}", "User-Agent": "DiscordBot (superaide, 1)"}
        self.http = client or httpx.Client(timeout=15)

    def _call(self, method: str, path: str, body: dict[str, Any] | None = None) -> httpx.Response:
        """One REST call. Waits out one rate limit; a rejected token or an unreachable Discord raises
        DeliveryFailed (and records the channel's health). Only exception types are logged: the URL is clean but the
        message of a library error can carry headers."""
        for attempt in (1, 2):
            try:
                r = self.http.request(method, f"{API}{path}", headers=self._headers, json=body)
            except httpx.HTTPError as exc:
                log.warning("discord %s failed: %s", path.split("/")[1], type(exc).__name__)
                health.record("discord", health.UNREACHABLE, f"Couldn't reach Discord ({type(exc).__name__})")
                raise health.DeliveryFailed("discord", health.UNREACHABLE, "Discord couldn't be reached") from None
            if r.status_code == 429 and attempt == 1:
                try:
                    wait = float(r.json().get("retry_after", 1))
                except ValueError, AttributeError:
                    wait = 1.0
                time.sleep(min(max(wait, 0.0), 5.0))
                continue
            break
        if r.status_code in AUTH_STATUSES:
            health.record("discord", health.AUTH_FAILED, "Discord rejected the bot token (401)")
            raise health.DeliveryFailed("discord", health.AUTH_FAILED, "the bot token was rejected")
        if r.status_code >= 500:
            health.record("discord", health.UNREACHABLE, f"Discord answered {r.status_code}")
            raise health.DeliveryFailed("discord", health.UNREACHABLE, f"Discord answered {r.status_code}")
        return r

    def working(self, chat_id: str, thread_id: str = "") -> DiscordWorking | None:
        return DiscordWorking(self, chat_id)

    def open_dm(self, identity: ChannelIdentity) -> str:
        """The id of the one-to-one channel with this person ("" when Discord will not open it)."""
        r = self._call("POST", "/users/@me/channels", {"recipient_id": identity.stable_key})
        if r.status_code != 200:
            log.warning("discord could not open a DM: %s", r.status_code)
            return ""
        try:
            found = r.json().get("id")
        except ValueError, AttributeError:
            return ""
        return found if isinstance(found, str) and found.isdigit() else ""

    def _send(self, channel: str, text: str, sources: Sources | None = None) -> str | bool:
        """The id of the first message Discord took, True when it gave none, False when it refused this one (the
        person blocked DMs, 403). Raises DeliveryFailed when the channel itself is down."""
        first = ""
        for rendered, _plain in fmt.outgoing(text, sources, render=lambda t: t, footer=fmt.plain_footer, limit=LIMIT):
            body = {"content": rendered, "allowed_mentions": {"parse": []}, "flags": SUPPRESS_EMBEDS}
            r = self._call("POST", f"/channels/{channel}/messages", body)
            if r.status_code not in (200, 201):
                log.warning("discord send refused: %s", r.status_code)
                return False
            if not first:
                try:
                    first = str(r.json().get("id") or "")
                except ValueError, AttributeError:
                    first = ""
        health.record("discord", health.OK)
        return first or True

    def send_dm(self, identity: ChannelIdentity, text: str) -> bool:
        channel = self.open_dm(identity)
        return bool(channel) and bool(self._send(channel, text))

    def send_to_context(
        self, context: Context, text: str, thread_id: str = "", sources: Sources | None = None
    ) -> str | bool:
        return self._send(context.external_id, text, sources)


# --- listening -----------------------------------------------------------------------------------------------------


class _Chats:
    """Updates of one DM run one at a time, in order; different DMs run side by side. Each runs in a copy of the
    listener's context, so it stays inside the same hired instance (the Telegram poller does the same)."""

    def __init__(self, workers: int = 4) -> None:
        self._pool = ThreadPoolExecutor(max_workers=workers, thread_name_prefix="discord-message")
        self._lock = threading.Lock()
        self._locks: dict[str, threading.Lock] = {}

    def submit(self, key: str, job: Callable[[], Any]) -> None:
        ctx = contextvars.copy_context()

        def run() -> None:
            with self._lock:
                gate = self._locks.setdefault(key, threading.Lock())
            with gate:
                try:
                    ctx.run(job)
                except Exception:
                    log.exception("failed to handle a discord message")

        self._pool.submit(run)

    def close(self) -> None:
        self._pool.shutdown(wait=False)


class DiscordGateway:
    """One bot's gateway session, kept open on its own thread until `close()`.

    A dropped connection is opened again (with a pause that grows to a minute); a refused token or intent is not
    retried, it is recorded as the channel's health so Connections says what to fix. Messages sent while the connection
    was down are not replayed (we do not resume sessions), the same trade the Telegram poller makes at a restart."""

    def __init__(
        self,
        token: str,
        handle: Callable[[InboundMessage], Any],
        *,
        url: str = GATEWAY_URL,
        connect: Callable[[str], Any] | None = None,
        pause: float = 5.0,
    ) -> None:
        self.token, self.handle, self.url, self._connect, self.pause = token, handle, url, connect, pause
        self.bot = bot_id_of(token)
        self._chats = _Chats()
        self._thread: threading.Thread | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._stop_event: asyncio.Event | None = None
        self._closed = threading.Event()
        self.fatal = ""  # why it gave up, when it did

    # lifecycle ------------------------------------------------------------------------------------------------------

    def connect(self) -> None:
        # A thread does not inherit the caller's context: carry it over, so the instance the runner entered (whose
        # health, settings and messages these are) is the one the listener runs in.
        ctx = contextvars.copy_context()
        self._thread = threading.Thread(
            target=ctx.run, args=(self._thread_main,), name=f"discord-{self.bot or 'bot'}", daemon=True
        )
        self._thread.start()

    def is_alive(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def close(self) -> None:
        self._closed.set()
        loop, stop = self._loop, self._stop_event
        if loop is not None and stop is not None:
            loop.call_soon_threadsafe(stop.set)
        self._chats.close()

    def _thread_main(self) -> None:
        try:
            asyncio.run(self.run())
        except Exception:
            log.exception("discord listener stopped")

    async def run(self) -> None:
        self._loop = asyncio.get_running_loop()
        self._stop_event = asyncio.Event()
        if self._closed.is_set():
            return
        delay = self.pause
        while not self._closed.is_set():
            try:
                reached_ready = await self._session()
            except _Fatal as exc:
                self.fatal = str(exc)
                log.warning("discord listener gave up: %s", exc)
                health.record("discord", health.AUTH_FAILED, str(exc))
                return
            except Exception as exc:
                log.warning("discord gateway error: %s", type(exc).__name__)
                reached_ready = False
            if self._closed.is_set():
                return
            delay = self.pause if reached_ready else min(delay * 2, 60.0)
            try:
                await asyncio.wait_for(self._stop_event.wait(), timeout=delay)
            except TimeoutError:
                pass

    # one connection --------------------------------------------------------------------------------------------------

    async def _session(self) -> bool:
        """One gateway connection from hello to close. True once it got READY (the token was accepted)."""
        import aiohttp

        assert self._stop_event is not None
        own_http = None
        if self._connect is None:
            own_http = aiohttp.ClientSession()
            ws = await own_http.ws_connect(self.url, max_msg_size=0)
        else:
            ws = await self._connect(self.url)
        ready = False
        seq: int | None = None
        acked = True
        heartbeat: asyncio.Task[None] | None = None
        try:
            hello = await self._receive(ws)
            if hello.get("op") != 10:
                return False
            interval = float((hello.get("d") or {}).get("heartbeat_interval", 41250)) / 1000.0

            async def beat() -> None:
                nonlocal acked
                await asyncio.sleep(interval * random.random())
                while True:
                    if not acked:  # no answer to the last beat: the connection is dead
                        await ws.close(code=4000)
                        return
                    acked = False
                    await ws.send_str(json.dumps({"op": 1, "d": seq}))
                    await asyncio.sleep(interval)

            heartbeat = asyncio.create_task(beat())
            await ws.send_str(
                json.dumps(
                    {
                        "op": 2,
                        "d": {
                            "token": self.token,
                            "intents": DIRECT_MESSAGES,
                            "properties": {"os": "linux", "browser": "superaide", "device": "superaide"},
                        },
                    }
                )
            )
            while not self._closed.is_set():
                frame = await self._receive(ws)
                if isinstance(frame.get("s"), int):
                    seq = frame["s"]
                op = frame.get("op")
                if op == 11:
                    acked = True
                elif op == 1:  # Discord asks for a beat now
                    await ws.send_str(json.dumps({"op": 1, "d": seq}))
                elif op in (7, 9):  # reconnect / invalid session: start a new session
                    return ready
                elif op == 0:
                    ready = self.on_dispatch(str(frame.get("t") or ""), frame.get("d")) or ready
            return ready
        except _Closed as closed:
            if closed.code in FATAL_CLOSE:
                raise _Fatal(f"{FATAL_CLOSE[closed.code]} ({closed.code})") from None
            return ready
        finally:
            if heartbeat is not None:
                heartbeat.cancel()
            await ws.close()
            if own_http is not None:
                await own_http.close()

    async def _receive(self, ws: Any) -> dict[str, Any]:
        import aiohttp

        assert self._stop_event is not None
        recv = asyncio.ensure_future(ws.receive())
        stop = asyncio.ensure_future(self._stop_event.wait())
        try:
            await asyncio.wait({recv, stop}, return_when=asyncio.FIRST_COMPLETED)
            if not recv.done():
                raise _Closed(1000)
            msg = recv.result()
        finally:
            if not recv.done():
                recv.cancel()
            stop.cancel()
        if msg.type in (aiohttp.WSMsgType.CLOSE, aiohttp.WSMsgType.CLOSED, aiohttp.WSMsgType.CLOSING):
            code = ws.close_code if isinstance(ws.close_code, int) else msg.data
            raise _Closed(code if isinstance(code, int) else None)
        if msg.type == aiohttp.WSMsgType.ERROR:
            raise _Closed(None)
        try:
            data = json.loads(msg.data)
        except TypeError, ValueError:
            return {}
        return data if isinstance(data, dict) else {}

    def on_dispatch(self, name: str, data: Any) -> bool:
        """Handle one gateway event. True for READY (the token and intents were accepted)."""
        if name == "READY" and isinstance(data, dict):
            user = data.get("user")
            if isinstance(user, dict) and isinstance(user.get("id"), str):
                self.bot = user["id"]
            health.record("discord", health.OK)
            return True
        if name == "MESSAGE_CREATE" and isinstance(data, dict):
            msg = parse_message(data, verified=True, bot=self.bot)  # an authenticated gateway session is the proof
            if msg is not None:
                self._chats.submit(f"chat:{msg.chat_id}", functools.partial(self.handle, msg))
        return False


class _Closed(Exception):
    def __init__(self, code: int | None) -> None:
        super().__init__(f"closed {code}")
        self.code = code


class _Fatal(Exception):
    """The gateway refused our token or intents: retrying cannot help."""


def gateway(token: str, handle: Callable[[InboundMessage], Any]) -> DiscordGateway:
    return DiscordGateway(token, handle)


MESSENGER_FACTORIES["discord"] = DiscordMessenger
