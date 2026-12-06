"""What Ava may do in the owner's Home Assistant, as the owner's own settings (issue #670, pattern of #433 and #667).

Two kinds of setting, both enforced in code by the tool (the prompt is never the only copy):
  - limits, "one value out of a few" (`CHOICES`), shown on the Limits page;
  - the allowlist (`devices`): exactly which entities Ava may see and which services she may ask to run. Empty by
    default, so connecting Home Assistant gives Ava access to nothing until the owner picks.

`SERVICES` is the whole catalogue of actions that can ever be asked for. Anything not in it is refused whatever the
owner or the model says: locks, alarms, garage doors and covers, scripts, automations, shell commands, restarts.
"""

from __future__ import annotations

from typing import Any

from sqlalchemy.orm import Session

from superaide.integrations.homeassistant import client as api
from superaide.skills.connector_settings import Choice, stored
from superaide.skills.connector_settings import load as load_raw

SKILL_ID = "superaide/home-assistant"
CARD_NAME = "Capabilities → Home Assistant"
CARD_LINK = "/dashboard/capabilities/homeassistant"
MAX_ENTITIES = 50

CHOICES: dict[str, Choice] = {
    "states_per_read": Choice(
        (10, 25, 50), 25, "Devices per look", "Most devices one look at your home may return.", "devices"
    ),
    "reads_per_hour": Choice(
        (10, 30, 100),
        30,
        "Home lookups per hour",
        "Looks at device states, so a runaway loop cannot keep asking your Home Assistant.",
        "lookups",
    ),
    "actions_per_hour": Choice(
        (3, 10, 30),
        10,
        "Device requests per hour",
        "Requests Ava may put in front of you in an hour. You still approve each one first.",
        "requests",
    ),
}


class Service:
    def __init__(self, label: str, data: dict[str, tuple[float, float]] | None = None) -> None:
        self.label = label
        self.data = data or {}  # allowed extra fields, each a number inside (low, high)


# domain.service -> what it does, and the only extra numbers it may carry.
SERVICES: dict[str, Service] = {
    "light.turn_on": Service("Turn a light on", {"brightness_pct": (1, 100), "color_temp_kelvin": (1500, 9000)}),
    "light.turn_off": Service("Turn a light off"),
    "light.toggle": Service("Toggle a light"),
    "switch.turn_on": Service("Turn a switch or plug on"),
    "switch.turn_off": Service("Turn a switch or plug off"),
    "switch.toggle": Service("Toggle a switch or plug"),
    "fan.turn_on": Service("Turn a fan on", {"percentage": (1, 100)}),
    "fan.turn_off": Service("Turn a fan off"),
    "climate.set_temperature": Service("Set a thermostat temperature", {"temperature": (5, 90)}),
    "media_player.media_play": Service("Play media"),
    "media_player.media_pause": Service("Pause media"),
    "media_player.volume_set": Service("Set a speaker's volume", {"volume_level": (0, 1)}),
    "scene.turn_on": Service("Activate a scene"),
    "input_boolean.turn_on": Service("Turn a helper switch on"),
    "input_boolean.turn_off": Service("Turn a helper switch off"),
}


def load(session: Session) -> dict[str, Any]:
    return load_raw(session, SKILL_ID, CHOICES)


def note(setting: str) -> str:
    label = CHOICES[setting].label
    return (
        f"(limited by the owner's Home Assistant setting “{label}”. They can change it under {CARD_NAME}: {CARD_LINK})"
    )


def devices(session: Session) -> dict[str, list[str]]:
    """The owner's allowlist, each entry re-checked: a hand-edited row can't widen what Ava may do."""
    row = stored(session, SKILL_ID)
    raw = ((row.settings if row is not None else None) or {}).get("devices") or {}
    entities = [e for e in raw.get("entities") or [] if isinstance(e, str) and api.valid_entity(e)]
    services = [s for s in raw.get("services") or [] if isinstance(s, str) and s in SERVICES]
    return {"entities": entities[:MAX_ENTITIES], "services": services}


def allows(session: Session, service: str, entity_id: str) -> bool:
    """A service on an entity is allowed when both are on the allowlist and the entity belongs to the service's
    domain (a light service never reaches a thermostat)."""
    allow = devices(session)
    return (
        service in SERVICES
        and service in allow["services"]
        and entity_id in allow["entities"]
        and entity_id.split(".", 1)[0] == service.split(".", 1)[0]
    )


def clean_data(service: str, raw: Any) -> dict[str, float | int]:
    """The extra fields a request may carry: only the ones this service allows, only numbers in range. Anything
    else raises ValueError with a plain reason."""
    spec = SERVICES[service].data
    if raw in (None, {}):
        return {}
    if not isinstance(raw, dict):
        raise ValueError("The extra settings must be a list of named numbers.")
    out: dict[str, float | int] = {}
    for key, value in raw.items():
        if key not in spec:
            allowed = ", ".join(spec) or "none"
            raise ValueError(f"{service} can't take “{str(key)[:40]}”. It can take: {allowed}.")
        if isinstance(value, bool) or not isinstance(value, int | float):
            raise ValueError(f"{key} must be a number.")
        low, high = spec[key]
        if not low <= value <= high:
            raise ValueError(f"{key} must be between {low} and {high}.")
        out[key] = value
    return out
