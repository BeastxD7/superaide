"""Home Assistant over its REST API (issue #670): read entity states, call one allow-listed service.

Home Assistant is the owner's own install on their own network, so this is the one integration that talks to a
private address. That is allowed only on a self-hosted Superaide (`DEPLOY_MODE=self_hosted`); on a hosted one the
SSRF guard (platform/security/urls.py) refuses every private address and nothing here can reach it. The guard also
runs on every connection (DNS rebinding, redirects), the cloud metadata address and link-local ranges stay refused,
and redirects are never followed.

Nothing here decides *whether* to read or act: integrations/homeassistant/skill.py and the owner's approvals do. Every
call takes an `httpx.Client`, so tests never touch a network. What the service sends back (entity names and
attributes can be set by other integrations or by other people) is untrusted: `clean_text` strips control characters
and caps the length before any of it can reach a model.
"""

from __future__ import annotations

import re
from typing import Any
from urllib.parse import quote

import httpx

from superaide.platform.security import urls

MAX_BODY = 2_000_000  # bytes taken from the service in one answer
ENTITY_RE = re.compile(r"^[a-z][a-z0-9_]{0,39}\.[a-z0-9][a-z0-9_]{0,99}$")
SERVICE_RE = re.compile(r"^[a-z][a-z0-9_]{0,39}\.[a-z][a-z0-9_]{0,59}$")
_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f‪-‮⁦-⁩]")
# The only attributes shown to the model: enough to answer "is it on, how warm is it".
SHOWN_ATTRIBUTES = (
    "unit_of_measurement",
    "device_class",
    "brightness",
    "temperature",
    "current_temperature",
    "hvac_action",
    "hvac_modes",
    "media_title",
    "battery_level",
)


class HomeAssistantError(Exception):
    """A plain-language reason a call failed; never carries the token or the address."""


class NotFound(HomeAssistantError):
    pass


def http_client() -> httpx.Client:
    """A client that can only reach what the SSRF guard accepts for this install; replaced in tests."""
    return urls.safe_client(allow_private=True, timeout=10, follow_redirects=False)


def clean_text(text: str, limit: int) -> str:
    """No control or bidi-override characters, single spaces, at most `limit` characters."""
    out = " ".join(_CONTROL.sub("", str(text)).split())
    return out if len(out) <= limit else out[: max(0, limit - 1)].rstrip() + "…"


def valid_entity(value: str) -> bool:
    return bool(ENTITY_RE.match(value or ""))


def valid_service(value: str) -> bool:
    return bool(SERVICE_RE.match(value or ""))


def check_address(raw: str) -> str:
    """The owner's address, cleaned and checked, or HomeAssistantError. Private addresses are allowed on a
    self-hosted install only; metadata and link-local addresses never."""
    if urls.hosted():
        raise HomeAssistantError(
            "Home Assistant can only be connected on a self-hosted Superaide: a hosted server can't reach your home."
        )
    try:
        return urls.check_base_url(raw, allow_private=True)
    except urls.UnsafeURL as exc:
        raise HomeAssistantError(str(exc)) from exc


def _headers(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}


def _read(r: httpx.Response) -> Any:
    if r.status_code in (401, 403):
        raise HomeAssistantError("Home Assistant didn't accept the access token. Create a new one and reconnect.")
    if r.status_code in (404, 405):
        raise NotFound("Home Assistant doesn't have that.")
    if r.status_code >= 400:
        raise HomeAssistantError(f"Home Assistant answered with an error ({r.status_code}).")
    if len(r.content) > MAX_BODY:
        raise HomeAssistantError("Home Assistant sent more than can be read here.")
    try:
        return r.json()
    except ValueError as exc:
        raise HomeAssistantError("Home Assistant sent something unreadable.") from exc


def _send(client: httpx.Client, method: str, base: str, path: str, token: str, **kw: Any) -> Any:
    try:
        r = client.request(method, f"{base}{path}", headers=_headers(token), **kw)
    except httpx.HTTPError as exc:  # includes the guard's refusal to connect
        raise HomeAssistantError("Couldn't reach Home Assistant just now. Is it on and is the address right?") from exc
    return _read(r)


def ping(client: httpx.Client, base: str, token: str) -> str:
    """Checks the address and token (GET /api/). Returns Home Assistant's own greeting, cut short."""
    data = _send(client, "GET", base, "/api/", token)
    return clean_text(str(data.get("message") or "API running."), 80) if isinstance(data, dict) else ""


def states(client: httpx.Client, base: str, token: str) -> list[dict[str, Any]]:
    data = _send(client, "GET", base, "/api/states", token)
    if not isinstance(data, list):
        return []
    return [d for d in data if isinstance(d, dict) and valid_entity(str(d.get("entity_id") or ""))]


def state(client: httpx.Client, base: str, token: str, entity_id: str) -> dict[str, Any]:
    if not valid_entity(entity_id):
        raise NotFound("That isn't a Home Assistant entity id.")
    data = _send(client, "GET", base, f"/api/states/{quote(entity_id, safe='')}", token)
    if not isinstance(data, dict):
        raise HomeAssistantError("Home Assistant sent something unreadable.")
    return data


def shown(entity: dict[str, Any]) -> dict[str, Any]:
    """What the model may see of one entity: id, name, state and a few plain attributes, all cleaned."""
    raw = entity.get("attributes")
    attrs: dict[str, Any] = raw if isinstance(raw, dict) else {}
    out: dict[str, Any] = {
        "entity_id": str(entity.get("entity_id") or ""),
        "name": clean_text(str(attrs.get("friendly_name") or entity.get("entity_id") or ""), 80),
        "state": clean_text(str(entity.get("state") or ""), 60),
        "changed": str(entity.get("last_changed") or "")[:19],
    }
    for key in SHOWN_ATTRIBUTES:
        value = attrs.get(key)
        if isinstance(value, bool | int | float):
            out[key] = value
        elif isinstance(value, str):
            out[key] = clean_text(value, 60)
        elif isinstance(value, list) and all(isinstance(v, str) for v in value):
            out[key] = [clean_text(v, 30) for v in value[:10]]
    return out


def call_service(
    client: httpx.Client, base: str, token: str, *, service: str, entity_id: str, data: dict[str, Any]
) -> None:
    """POST /api/services/<domain>/<service> for exactly one entity. The body is built here from checked parts."""
    if not valid_service(service) or not valid_entity(entity_id):
        raise HomeAssistantError("That isn't a valid device action.")
    domain, name = service.split(".", 1)
    _send(client, "POST", base, f"/api/services/{domain}/{name}", token, json={**data, "entity_id": entity_id})
