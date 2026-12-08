# ci-module: software_factory
"""#732 over HTTP: the owner signs a PRD baseline through an authenticated, CSRF-checked request; nobody else can."""

from __future__ import annotations

import uuid

import pytest
from sqlalchemy import select

from superaide.app import accounts
from superaide.identity.auth.models import UserAccount
from superaide.platform.db.session import session_scope
from superaide.platform.tenancy.context import use_instance
from superaide.software_factory import api
from superaide.software_factory.models import Approval
from superaide.software_factory.prd import DraftRequirement, DraftScenario, PrdDraft
from tests.api_support import OTHER, OWNER, hire, signup

BASE = "/app/factory/projects"


def _project_of(email: str, name: str, finalize: bool = True) -> tuple[uuid.UUID, str]:
    """A project in the instance this account hired, finalized; returns (project id, content hash)."""
    with session_scope() as s:
        user = s.scalar(select(UserAccount).where(UserAccount.email_normalized == email))
        scope, person_id = accounts.instance_of(s, user.id)
    with use_instance(scope), session_scope() as s:
        project = api.create_project(s, person_id, name)
        sc = DraftScenario(title="Sign in", given=["a user"], when=["they sign in"], then=["they see the list"])
        api.prd.apply_draft(
            s,
            project.id,
            PrdDraft(requirements=[DraftRequirement(title=f"Log in to {name}", description="x", scenarios=[sc])]),
        )
        digest = api.prd.finalize(s, project.id).content_hash if finalize else ""
        return project.id, digest


@pytest.fixture
def pid_hash(owner) -> tuple[uuid.UUID, str]:
    return _project_of(OWNER["email"], "Invoice tracker")


def _sign(client, pid, digest, decision="approved", note=""):
    return client.post(
        f"{BASE}/{pid}/approvals/prd-baseline", json={"decision": decision, "content_hash": digest, "note": note}
    )


def test_the_owner_reads_the_status_signs_and_sees_the_record(owner, pid_hash):
    pid, digest = pid_hash
    st = owner.get(f"{BASE}/{pid}/baseline").json()
    assert (st["state"], st["content_hash"]) == ("awaiting", digest)
    r = _sign(owner, pid, digest, note="Looks right")
    assert r.status_code == 200, r.text
    body = r.json()
    assert (body["kind"], body["decision"], body["content_hash"], body["note"]) == (
        "prd_baseline", "approved", digest, "Looks right",
    )  # fmt: skip
    assert owner.get(f"{BASE}/{pid}/baseline").json()["state"] == "approved"
    page = owner.get(f"{BASE}/{pid}/approvals").json()
    assert [i["id"] for i in page["items"]] == [body["id"]] and page["has_more"] is False


def test_the_approval_list_is_paginated(owner, pid_hash):
    pid, digest = pid_hash
    assert _sign(owner, pid, digest, "rejected").status_code == 200
    assert _sign(owner, pid, digest, "approved").status_code == 200
    first = owner.get(f"{BASE}/{pid}/approvals", params={"limit": 1}).json()
    assert len(first["items"]) == 1 and first["has_more"] is True and first["next_cursor"]
    second = owner.get(f"{BASE}/{pid}/approvals", params={"limit": 1, "cursor": first["next_cursor"]}).json()
    assert second["items"][0]["decision"] == "rejected" and second["has_more"] is False
    assert owner.get(f"{BASE}/{pid}/approvals", params={"limit": 0}).status_code == 422
    assert owner.get(f"{BASE}/{pid}/approvals", params={"cursor": "junk"}).status_code == 422


def test_the_stale_hash_an_unfinalized_prd_and_bad_bodies_are_refused(owner, pid_hash):
    pid, digest = pid_hash
    assert _sign(owner, pid, "0" * 64).status_code == 409
    for bad in ({}, {"decision": "approved"}, {"decision": "maybe", "content_hash": digest},
                {"decision": "approved", "content_hash": "short"},
                {"decision": "approved", "content_hash": digest, "note": "n" * 501},
                {"decision": "approved", "content_hash": digest, "person": str(uuid.uuid4())}):  # fmt: skip
        assert owner.post(f"{BASE}/{pid}/approvals/prd-baseline", json=bad).status_code == 422, bad
    other_pid, _ = _project_of(OWNER["email"], "Draft only", finalize=False)
    assert _sign(owner, other_pid, digest).status_code == 409
    with session_scope() as s:
        assert s.scalar(select(Approval.id)) is None


def test_another_owners_project_is_a_404_and_cannot_be_signed(owner, browser, pid_hash):
    pid, digest = pid_hash
    rival = browser()
    assert signup(rival, **OTHER).status_code == 200 and hire(rival).status_code == 200
    mine, mine_hash = _project_of(OTHER["email"], "Rota planner")
    for method, path, body in (
        ("GET", f"{BASE}/{pid}/baseline", None),
        ("GET", f"{BASE}/{pid}/approvals", None),
        ("POST", f"{BASE}/{pid}/approvals/prd-baseline", {"decision": "approved", "content_hash": digest}),
    ):
        r = rival.request(method, path, json=body)
        assert r.status_code == 404, (method, path, r.text)
    assert _sign(rival, mine, digest).status_code == 409  # A's hash does not sign B's project
    assert _sign(rival, mine, mine_hash).status_code == 200
    assert owner.get(f"{BASE}/{pid}/baseline").json()["state"] == "awaiting"  # nothing crossed over
    assert owner.get(f"{BASE}/{pid}/approvals").json()["items"] == []  # B's signature is not on A


def test_signed_out_and_without_the_csrf_header_nothing_is_signed(owner, browser, pid_hash):
    pid, digest = pid_hash
    assert _sign(browser(), pid, digest).status_code == 401
    plain = browser(csrf=False)
    plain.cookies.set("superaide_session", owner.cookies.get("superaide_session"))
    assert _sign(plain, pid, digest).status_code == 403
    with session_scope() as s:
        assert s.scalar(select(Approval.id)) is None
