"""/app/homeassistant: connect the owner's own Home Assistant and choose which devices and actions Ava may use.

Owner only, CSRF-checked, per instance. Self-hosted installs only: on a hosted server every route that would reach a
private address answers 409. The address goes through the SSRF guard before it is saved (and again on every
connection), the access token is verified against Home Assistant, then sealed in the vault. Responses never carry the
token; the address is shown as a hint. The reading limits live under `/app/homeassistant/read-settings`.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable
from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select

from superaide.app.deps import owner_person_id
from superaide.identity.auth.routes import current_user_id, reject_nul_text, require_csrf_header
from superaide.integrations.homeassistant import client as api
from superaide.integrations.homeassistant import settings as ha_settings
from superaide.integrations.homeassistant import skill as home
from superaide.platform.audit import audit
from superaide.platform.db.session import session_scope
from superaide.platform.security import urls
from superaide.skills.connector_settings import last_changed
from superaide.skills.models import InstalledSkill


class ConnectBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    url: str = Field(min_length=8, max_length=300)
    token: str = Field(min_length=20, max_length=2048)


class AllowlistBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    entities: list[str] = Field(default_factory=list, max_length=ha_settings.MAX_ENTITIES)
    services: list[str] = Field(default_factory=list, max_length=len(ha_settings.SERVICES))


def _require_installed(s: Any) -> None:
    if home.installed(s) is None:
        raise HTTPException(409, "Install the Home Assistant capability first.")


def _require_available() -> None:
    if urls.hosted():
        raise HTTPException(409, home.HOSTED)


def make_router(get_agent: Callable[[], Any]) -> APIRouter:
    router = APIRouter(
        prefix="/app/homeassistant",
        tags=["Owner: Home Assistant"],
        dependencies=[Depends(require_csrf_header), Depends(reject_nul_text)],
    )

    def view() -> dict[str, Any]:
        with session_scope() as s:
            return {**home.status(s), "last_changed": last_changed(s, "ha_allowlist", lambda d: ["devices"])}

    @router.get(
        "",
        summary="Home Assistant capability status",
        description="Installed, available (self-hosted only), connected, and the allowlist. Never a token.",
    )
    def status(_: uuid.UUID = Depends(owner_person_id)) -> dict[str, Any]:
        return view()

    @router.post(
        "/connect",
        summary="Connect your Home Assistant",
        description=(
            "Takes the address of your own Home Assistant and a long-lived access token. Self-hosted installs only; "
            "the address is checked by the SSRF guard, the token is verified, then both are sealed in the vault."
        ),
    )
    def connect(
        body: ConnectBody, _: uuid.UUID = Depends(owner_person_id), user_id: uuid.UUID = Depends(current_user_id)
    ) -> dict[str, Any]:
        _require_available()
        with session_scope() as s:
            _require_installed(s)
        try:
            address = api.check_address(body.url)
            api.ping(api.http_client(), address, body.token.strip())
        except api.HomeAssistantError as exc:
            raise HTTPException(400, str(exc)) from exc
        with session_scope() as s:
            home.save_connection(s, address, body.token.strip(), user_id=user_id)
        return view()

    @router.post(
        "/disconnect",
        summary="Disconnect Home Assistant",
        description="Removes the saved address and token from the vault. The allowlist is kept.",
    )
    def disconnect(_: uuid.UUID = Depends(owner_person_id), user_id: uuid.UUID = Depends(current_user_id)) -> dict:
        with session_scope() as s:
            home.disconnect(s, user_id=user_id)
        return view()

    @router.get(
        "/devices",
        summary="Devices you could allow",
        description="Entities found in your Home Assistant (id and name) and the actions Ava can ever be allowed.",
    )
    def devices(_: uuid.UUID = Depends(owner_person_id)) -> dict[str, Any]:
        services = [{"service": k, "label": v.label} for k, v in ha_settings.SERVICES.items()]
        with session_scope() as s:
            try:
                if urls.hosted() or home.installed(s) is None:
                    return {"entities": [], "services": services}  # nothing to look at here
                base, tok = home.ready(s)
            except home.NotReady:
                return {"entities": [], "services": services}
        try:
            found = api.states(api.http_client(), base, tok)
        except api.HomeAssistantError as exc:
            raise HTTPException(502, str(exc)) from exc
        domains = {sv.split(".", 1)[0] for sv in ha_settings.SERVICES}
        entities = sorted(
            (
                {
                    "entity_id": e["entity_id"],
                    "name": api.clean_text(str((e.get("attributes") or {}).get("friendly_name") or e["entity_id"]), 80),
                }
                for e in found
                if e["entity_id"].split(".", 1)[0] in domains
                or e["entity_id"].startswith(("sensor.", "binary_sensor."))
            ),
            key=lambda d: d["entity_id"],
        )[:500]
        return {"entities": entities, "services": services}

    @router.put(
        "/allowlist",
        summary="Choose the devices and actions Ava may use",
        description=(
            "Replaces the allowlist. Ava sees only these entities and may ask for only these actions, only on "
            "entities of the same kind, and each request still waits for your yes. Empty means nothing."
        ),
    )
    def allowlist(body: AllowlistBody, _: uuid.UUID = Depends(owner_person_id)) -> dict[str, Any]:
        bad = [e for e in body.entities if not api.valid_entity(e)]
        if bad:
            raise HTTPException(422, f"Not a Home Assistant entity id: {bad[0][:60]}")
        unknown = [sv for sv in body.services if sv not in ha_settings.SERVICES]
        if unknown:
            raise HTTPException(422, f"Ava can't be allowed to do that: {unknown[0][:60]}")
        with session_scope() as s:
            _require_installed(s)
            row = s.scalar(select(InstalledSkill).where(InstalledSkill.skill_id == home.SKILL_ID))
            assert row is not None
            entities, services = list(dict.fromkeys(body.entities)), list(dict.fromkeys(body.services))
            row.settings = {**(row.settings or {}), "devices": {"entities": entities, "services": services}}
            audit(s, "skills", "ha_allowlist", entities=len(entities), services=len(services), changed=["devices"])
        return view()

    return router
