"""Three settings profiles: strict, standard, relaxed (issue #406).

One choice per owner instead of a handful of switches. Each profile is data (`PROFILES`), the owner's choice is
stored per instance (`agent_state`, key `settings:profile`), and the code that used to read a global setting reads
`effective(name)` instead.

A profile only sets how many extra checks the owner gets, and every one of them is a switch that can add friction
and nothing else. The floors stay in code and no profile has a knob for them: who someone is (identity), what a
sender may see (the audience gate), that a side effect needs the owner's approval, and that an approval is bound
to the content the owner saw (`APPROVAL_BINDING`, strict by default). How long a request waits stays the owner's own
audited choice under "Reminders and approvals".

For one knob the value in force is: on if the operator turned it on in the server settings (an operator can force a
safety add-on on; a profile never switches that off), or else on if the owner's profile has it on. An owner who has
not chosen (accounts from before profiles) keeps exactly the server's value, so nothing changes on upgrade. New
owners get `standard` when they hire.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Final

from sqlalchemy.orm import Session

from superaide.platform.config import get_settings
from superaide.policy.killswitch import get_state

KEY: Final = "settings:profile"
DEFAULT_FOR_NEW_OWNERS: Final = "standard"

# The knobs a profile sets, each the name of a boolean setting that can only add a check.
KNOBS: Final = (
    "rubber_stamp_brake_enabled",
    "footprint_guard_enabled",
    "second_opinion_enabled",
)
# What no profile can reach (shown to the owner and in the docs; enforced where each one lives).
FLOORS: Final = (
    "Who someone is: people are known only by their platform id, never by a name in a message.",
    "What a sender may see: memories are filtered by audience inside the database query.",
    "Anything that sends or changes something waits for your yes.",
    "An approval runs only the content you saw (it is bound to it).",
)


@dataclass(frozen=True)
class Profile:
    key: str
    label: str
    summary: str
    example: str
    settings: dict[str, bool]


PROFILES: Final[dict[str, Profile]] = {
    "strict": Profile(
        "strict",
        "Strict",
        "Ava checks more. The brake slows you down when you approve very fast, a message that names people outside "
        "your contacts is flagged on its card, and she gets a second opinion when you ask her to judge your own idea "
        "(a few extra small-model calls inside your spend cap).",
        "Ava drafts a reply to Rahul Verma. You tap yes in two seconds without reading: the next risky card needs a "
        "typed reason first.",
        {"rubber_stamp_brake_enabled": True, "footprint_guard_enabled": True, "second_opinion_enabled": True},
    ),
    "standard": Profile(
        "standard",
        "Standard",
        "The recommended balance. The brake steps in only when your approvals look like rubber-stamping, and a message "
        "that names people outside your contacts is flagged on its card.",
        "Ava drafts a note to Priya Tan that mentions Meera Iyer, who is not in your contacts: the card says so before "
        "you approve.",
        {"rubber_stamp_brake_enabled": True, "footprint_guard_enabled": True, "second_opinion_enabled": False},
    ),
    "relaxed": Profile(
        "relaxed",
        "Relaxed",
        "Ava adds no extra checks of her own: no brake, no outside-names flag. She still asks before she sends or "
        "changes anything, and who may see what never loosens.",
        "Ava drafts a message for Ananya Menon. You approve it as you see it, as fast as you like.",
        {"rubber_stamp_brake_enabled": False, "footprint_guard_enabled": False, "second_opinion_enabled": False},
    ),
}

# Plain words for the settings page and the documentation table.
KNOB_LABELS: Final[dict[str, str]] = {
    "rubber_stamp_brake_enabled": "Brake when you approve very fast",
    "footprint_guard_enabled": "Flag messages that name people outside your contacts",
    "second_opinion_enabled": "Second opinion when you ask Ava to judge your own idea",
}


def stored(session: Session) -> str | None:
    """The owner's chosen profile in the instance in scope, None when they have not chosen (or it is unknown)."""
    chosen = get_state(session, KEY).get("profile")
    return chosen if chosen in PROFILES else None


def source(session: Session, name: str) -> str:
    """Who has this knob on right now: operator | profile | server (nobody chose; the server's own value)."""
    if getattr(get_settings(), name):
        return "operator"
    return "profile" if stored(session) else "server"


def value_for(session: Session, name: str) -> bool:
    if getattr(get_settings(), name):  # the server turned it on: a profile never switches it off
        return True
    chosen = stored(session)
    return chosen is not None and PROFILES[chosen].settings[name]


def effective(name: str, session: Session | None = None) -> bool:
    """Whether the knob is on for the instance in scope. Pass the session you already hold; without one a short
    read-only session is opened."""
    assert name in KNOBS, name
    if session is not None:
        return value_for(session, name)
    from superaide.platform.db.session import session_scope

    with session_scope() as s:
        return value_for(s, name)


def set_profile(session: Session, profile: str) -> None:
    from superaide.policy.killswitch import set_state

    set_state(session, KEY, {"profile": profile})


def table() -> list[dict[str, object]]:
    """The documented table: one row per knob, one column per profile."""
    return [{"knob": k, "label": KNOB_LABELS[k], **{p: PROFILES[p].settings[k] for p in PROFILES}} for k in KNOBS]


def markdown_table() -> str:
    """The documented table (docs/settings-profiles.md carries this text; a test keeps them equal)."""

    def cell(v: object) -> str:
        return "on" if v else "off"

    rows = ["| Switch | Strict | Standard | Relaxed |", "| --- | --- | --- | --- |"]
    for r in table():
        rows.append(f"| {r['label']} | {cell(r['strict'])} | {cell(r['standard'])} | {cell(r['relaxed'])} |")
    return "\n".join(rows)
