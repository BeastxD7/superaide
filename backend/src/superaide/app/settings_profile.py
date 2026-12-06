"""/app/profile: the owner's one-choice settings profile (strict, standard, relaxed; issue #406).

Owner only, CSRF-checked, per instance. GET lists the three profiles with what each sets, the one in force and,
for every knob, who decides it right now (the profile, the operator's environment, or the server default for an
owner who has not chosen). PUT changes the choice and writes one audit line. The floors (identity, audience gate,
approvals, content-bound approvals) are not in the table and no profile reaches them.
"""

from __future__ import annotations

import uuid
from typing import Any, Literal

from fastapi import APIRouter, Depends
from pydantic import BaseModel, ConfigDict
from sqlalchemy import select
from sqlalchemy.orm import Session

from superaide.app.deps import owner_person_id
from superaide.identity.auth.routes import reject_nul_text, require_csrf_header
from superaide.platform.audit import audit
from superaide.platform.db.models import AuditLog
from superaide.platform.db.session import session_scope
from superaide.policy.api import profiles

EVENT = "settings_profile_changed"


class ProfileBody(BaseModel):
    model_config = ConfigDict(extra="forbid")
    profile: Literal["strict", "standard", "relaxed"]


def view(session: Session) -> dict[str, Any]:
    chosen = profiles.stored(session)
    last = session.scalar(select(AuditLog).where(AuditLog.action == EVENT).order_by(AuditLog.created_at.desc()))
    return {
        "profile": chosen,
        "default_for_new": profiles.DEFAULT_FOR_NEW_OWNERS,
        "profiles": [
            {"key": p.key, "label": p.label, "summary": p.summary, "example": p.example, "settings": p.settings}
            for p in profiles.PROFILES.values()
        ],
        "table": profiles.table(),
        "floors": list(profiles.FLOORS),
        "effective": [
            {
                "knob": k,
                "label": profiles.KNOB_LABELS[k],
                "value": profiles.value_for(session, k),
                "source": profiles.source(session, k),
            }
            for k in profiles.KNOBS
        ],
        "last_changed": {"by": "you", "at": last.created_at.isoformat()} if last is not None else None,
    }


def make_router() -> APIRouter:
    router = APIRouter(
        prefix="/app/profile",
        tags=["Owner: Settings"],
        dependencies=[Depends(require_csrf_header), Depends(reject_nul_text)],
    )

    @router.get(
        "",
        summary="Your settings profile",
        description="The three profiles, what each sets, the one you chose and what is in force for each switch.",
    )
    def get_profile(_: uuid.UUID = Depends(owner_person_id)) -> dict[str, Any]:
        with session_scope() as s:
            return view(s)

    @router.put(
        "",
        summary="Choose your settings profile",
        description="strict, standard or relaxed. Never weakens identity, who may see what or the need for your yes.",
    )
    def put_profile(body: ProfileBody, _: uuid.UUID = Depends(owner_person_id)) -> dict[str, Any]:
        with session_scope() as s:
            before = profiles.stored(s)
            profiles.set_profile(s, body.profile)
            if before != body.profile:
                audit(s, "policy", EVENT, before=before, after=body.profile)
            return view(s)

    return router
