"""The one list of channels ("doors") and what each can do (ADR 0016).

Every place that used to repeat `("telegram", "slack")` or a `{"telegram": "Telegram", ...}` dict derives it from
here, so a new channel is an adapter module plus one entry below, with no edits in the receptionist core. A spec
only states facts about the platform; code reads them to render limits honestly (a push that cannot be sent first is
held in the app and the owner told why), and nothing here is ever shown to the model as a rule.

This module imports nothing from the rest of the package, so any module can use it without a cycle.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import timedelta


@dataclass(frozen=True)
class ChannelSpec:
    name: str  # the provider key on InboundMessage, ChannelIdentity and the vault: lower case
    display: str  # what the owner reads: "Discord"
    token_label: str  # "bot token", for "the bot token was rejected"
    credentials: tuple[str, ...]  # vault names the owner supplies
    max_chars: int  # one message's limit; longer replies are split by code, never cut silently
    can_send_first: bool = False  # may we open a conversation (False: the person wrote, or shares a space, first)
    can_edit: bool = False  # the messenger has edit_message
    has_buttons: bool = False  # the messenger has send_buttons
    reply_window: timedelta | None = None  # a window after their last message in which we may answer (WhatsApp 24 h)
    bound_to_endpoint: bool = True  # a link is tied to the bot/app that confirmed it (identity/resolver.py)
    needs_consent: bool = False  # opt-in recorded, STOP honoured (SMS, WhatsApp)
    # Always offered to the owner as somewhere to link, even before it is connected. A channel that is not core is
    # mentioned in Ava's prompt and in "not linked" lines only once its credentials are saved.
    core: bool = False


CHANNELS: dict[str, ChannelSpec] = {}


def register(spec: ChannelSpec) -> ChannelSpec:
    CHANNELS[spec.name] = spec
    return spec


register(
    ChannelSpec("telegram", "Telegram", "bot token", ("bot_token",), 4096, can_edit=True, has_buttons=True, core=True)
)
register(
    ChannelSpec(
        "slack",
        "Slack",
        "Slack token",
        ("bot_token", "app_token"),
        3900,
        can_send_first=True,  # chat.postMessage to a user id opens the DM
        core=True,
        can_edit=True,
        has_buttons=True,
    )
)
register(
    ChannelSpec(
        "discord",
        "Discord",
        "bot token",
        ("bot_token",),
        2000,
        can_send_first=True,  # POST /users/@me/channels opens a DM; Discord refuses it only if the person blocked DMs
    )
)


def providers() -> tuple[str, ...]:
    return tuple(CHANNELS)


def names() -> dict[str, str]:
    """provider -> display name."""
    return {p: s.display for p, s in CHANNELS.items()}


def display(provider: str) -> str:
    spec = CHANNELS.get(provider)
    return spec.display if spec else provider.capitalize()


def bound_providers() -> tuple[str, ...]:
    return tuple(p for p, s in CHANNELS.items() if s.bound_to_endpoint)
