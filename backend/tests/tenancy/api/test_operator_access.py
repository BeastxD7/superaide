"""ADR 0009 T8: the operator console is metadata by default; owner content is break-glass.

Seeing an owner's people, conversations, memories, approvals or log (or linking accounts)
needs a reason, names one instance, and is written to that owner's own log, which the
owner can read in the app.
"""

from __future__ import annotations

import json

import pytest
from sqlalchemy import select

from superaide.identity.auth.models import UserAccount
from superaide.platform.config import get_settings
from superaide.platform.db.models import AuditLog
from superaide.platform.db.session import session_scope
from superaide.platform.tenancy.context import all_instances
from superaide.platform.tenancy.models import InstanceMember
from tests.api_support import OTHER, OWNER, hire, signup

ADMIN = {"Authorization": "Bearer test-admin-token"}
# Secret markers must contain a non-hex letter ("zq"): responses carry random hex ids (uuids, request_id), and a
# plain number like 4417 turns up inside one now and then, failing "not in response.text" checks at random.
REASON = "owner reported a missing reminder"
CONTENT = ["/api/people", "/api/conversations", "/api/events", "/api/memories", "/api/approvals", "/api/audit"]


@pytest.fixture
def owners(browser, monkeypatch):
    monkeypatch.setattr(get_settings(), "allow_many_owners", True)
    a, b = browser(), browser()
    signup(a), hire(a)
    signup(b, **OTHER), hire(b)
    assert a.post("/app/chat", json={"text": "Remember that my locker code is zq4417"}).status_code == 200
    assert b.post("/app/chat", json={"text": "Remember that my bike lock code is zq9032"}).status_code == 200
    return a, b


def instance_id(email: str) -> str:
    with session_scope() as s:
        user = s.scalar(select(UserAccount).where(UserAccount.email_normalized == email))
        assert user is not None
        member = s.scalar(select(InstanceMember).where(InstanceMember.user_id == user.id))
        assert member is not None
        return str(member.agent_id)


def accesses() -> list[AuditLog]:
    with all_instances(), session_scope() as s:
        rows = s.scalars(select(AuditLog).where(AuditLog.action == "operator_access")).all()
        s.expunge_all()
        return list(rows)


@pytest.mark.parametrize("path", CONTENT)
@pytest.mark.parametrize("reason", [None, "", "because", "         x"])
def test_owner_content_needs_a_reason(browser, owners, path, reason):
    headers = ADMIN | ({"X-Operator-Reason": reason} if reason is not None else {})
    r = browser(csrf=False).get(path, headers=headers)
    assert r.status_code == 403 and r.json()["detail"]["code"] == "reason_required"
    assert "zq4417" not in r.text and accesses() == []


def test_linking_needs_a_reason_too(browser, owners):
    c = browser()
    for action in ("link", "unlink"):
        r = c.post(f"/api/identities/00000000-0000-4000-8000-0000000000aa/{action}", json={}, headers=ADMIN)
        assert r.status_code == 403


def test_metadata_needs_no_reason_and_shows_no_owner(browser, owners):
    c = browser(csrf=False)
    for path in ("/api/overview", "/api/spend", "/api/instances"):
        assert c.get(path, headers=ADMIN).status_code == 200, path
    listed = c.get("/api/instances", headers=ADMIN).json()
    assert len(listed) == 2 and all(i["counts"]["memories"] >= 1 for i in listed)
    assert [i["profile"] for i in listed] == ["standard", "standard"]  # each owner's settings profile (#406)
    text = json.dumps(listed)
    for private in (OWNER["name"], OWNER["email"], OTHER["name"], OTHER["email"], "zq4417", "zq9032"):
        assert private not in text
    assert accesses() == []


def test_break_glass_opens_one_instance_and_tells_its_owner(browser, owners):
    a, b = owners
    c = browser(csrf=False)
    b_id = instance_id(OTHER["email"])
    r = c.get("/api/memories", headers=ADMIN | {"X-Operator-Reason": REASON, "X-Operator-Instance": b_id})
    assert r.status_code == 200
    assert "zq9032" in r.text and "zq4417" not in r.text  # only the instance named
    [row] = accesses()
    assert str(row.agent_id) == b_id and row.actor == "operator"
    assert row.detail["reason"] == REASON and row.detail["path"] == "/api/memories"
    # The owner sees it in the app; the other owner doesn't.
    seen = b.get("/app/access-log").json()
    assert seen == [{"id": seen[0]["id"], "at": seen[0]["at"], "what": "/api/memories", "reason": REASON}]
    assert a.get("/app/access-log").json() == []


def test_without_an_instance_named_the_servers_first_is_opened(browser, owners):
    a, _ = owners
    r = browser(csrf=False).get("/api/memories", headers=ADMIN | {"X-Operator-Reason": REASON})
    assert r.status_code == 200 and "zq4417" in r.text and "zq9032" not in r.text
    assert len(a.get("/app/access-log").json()) == 1


@pytest.mark.parametrize("instance", ["not-a-uuid", "00000000-0000-4000-8000-0000000000ff"])
def test_an_unknown_instance_is_refused(browser, owners, instance):
    r = browser(csrf=False).get(
        "/api/memories", headers=ADMIN | {"X-Operator-Reason": REASON, "X-Operator-Instance": instance}
    )
    assert r.status_code == 404 and accesses() == []


TYPED = "The owner’s reminder never arrived — Priya Sharma, Delhi (क) 100%"


def test_a_percent_encoded_reason_is_recorded_as_typed(browser, owners):
    from urllib.parse import quote

    headers = ADMIN | {"X-Operator-Reason": quote(TYPED), "X-Operator-Reason-Encoding": "uri"}
    assert browser(csrf=False).get("/api/memories", headers=headers).status_code == 200
    [row] = accesses()
    assert row.detail["reason"] == TYPED


def test_a_plain_reason_with_a_percent_sign_is_not_decoded(browser, owners):
    # Without the encoding marker the header is taken literally (older clients, curl).
    reason = "100%25 of reminders were late"
    r = browser(csrf=False).get("/api/memories", headers=ADMIN | {"X-Operator-Reason": reason})
    assert r.status_code == 200
    [row] = accesses()
    assert row.detail["reason"] == reason


def test_an_encoded_reason_that_is_too_short_is_still_refused(browser, owners):
    headers = ADMIN | {"X-Operator-Reason": "%20%20short%20%20", "X-Operator-Reason-Encoding": "uri"}
    r = browser(csrf=False).get("/api/memories", headers=headers)
    assert r.status_code == 403 and r.json()["detail"]["code"] == "reason_required"
    assert accesses() == []
