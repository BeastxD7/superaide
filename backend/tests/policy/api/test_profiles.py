# ci-module: policy
"""Settings profiles (#406): strict, standard, relaxed. Offline, fake model."""

from __future__ import annotations

import pathlib

import pytest
from sqlalchemy import select

from superaide.approvals import footprint
from superaide.identity.models import Person
from superaide.identity.resolver import Sender
from superaide.identity.trust import Trust
from superaide.platform.config import get_settings
from superaide.platform.db.models import AgentState, AuditLog
from superaide.platform.db.session import session_scope
from superaide.policy import profiles
from superaide.policy.actions import decide
from superaide.policy.profiles import KNOBS, PROFILES, effective

DOC = pathlib.Path(__file__).resolve().parents[4] / "docs" / "settings-profiles.md"


def choose(owner, name):
    r = owner.put("/app/profile", json={"profile": name})
    assert r.status_code == 200, r.text
    return r.json()


def sender() -> Sender:
    with session_scope() as s:
        p = Person(display_name="Jordan Whitfield", relation="manager")
        s.add(p)
        s.flush()
        s.expunge(p)
    return Sender(identity=None, person=p, trust=int(Trust.STEPPED_UP))


# --- the table is data, and the floors are not in it ---------------------------------------------------------


def test_every_profile_sets_every_knob_and_nothing_else():
    for p in PROFILES.values():
        assert set(p.settings) == set(KNOBS), p.key


def test_no_knob_reaches_a_floor():
    """Identity, the audience gate, approvals and content binding have no knob in any profile."""
    forbidden = ("binding", "audience", "identity", "trust", "approval_require", "stepup", "killswitch", "frozen")
    assert not [k for k in KNOBS if any(f in k for f in forbidden)]
    assert get_settings().approval_binding == "strict"  # the binding floor is the server's, strict by default


def test_every_knob_only_adds_friction_and_goes_down_from_strict_to_relaxed():
    s, st, r = (PROFILES[k].settings for k in ("strict", "standard", "relaxed"))
    for flag in KNOBS:
        assert s[flag] >= st[flag] >= r[flag], flag
    assert not any(r.values())  # relaxed adds no check of its own


def test_the_documented_table_is_the_one_in_code():
    assert profiles.markdown_table() in DOC.read_text()


# --- the API -------------------------------------------------------------------------------------------------


def test_a_new_owner_starts_on_standard(owner):
    view = owner.get("/app/profile").json()
    assert view["profile"] == "standard" and view["default_for_new"] == "standard"
    assert [p["key"] for p in view["profiles"]] == ["strict", "standard", "relaxed"]
    assert all(p["summary"] and p["example"] for p in view["profiles"])
    assert len(view["floors"]) == 4
    assert {e["knob"]: e["source"] for e in view["effective"]}["rubber_stamp_brake_enabled"] == "profile"


def test_choosing_changes_what_is_in_force_and_is_audited(owner):
    view = choose(owner, "strict")
    assert {e["knob"]: e["value"] for e in view["effective"]} == dict.fromkeys(KNOBS, True)
    assert view["last_changed"]["by"] == "you"
    choose(owner, "strict")  # the same again: no second audit line
    with session_scope() as s:
        rows = list(s.scalars(select(AuditLog).where(AuditLog.action == "settings_profile_changed")))
    assert [(r.detail["before"], r.detail["after"]) for r in rows] == [("standard", "strict")]


@pytest.mark.parametrize("bad", ["", "paranoid", "STRICT", None, 3])
def test_an_unknown_profile_is_refused(owner, bad):
    assert owner.put("/app/profile", json={"profile": bad}).status_code == 422
    assert owner.put("/app/profile", json={"profile": "strict", "approval_binding": "off"}).status_code == 422
    assert owner.get("/app/profile").json()["profile"] == "standard"


def test_the_choice_needs_the_csrf_header_and_a_signed_in_owner(browser, owner, other):
    plain = browser(csrf=False)
    plain.cookies.set("superaide_session", owner.cookies.get("superaide_session"))
    assert plain.put("/app/profile", json={"profile": "relaxed"}).status_code == 403
    assert browser().put("/app/profile", json={"profile": "relaxed"}).status_code == 401
    assert other.put("/app/profile", json={"profile": "relaxed"}).status_code == 403
    assert other.get("/app/profile").status_code == 403
    assert owner.get("/app/profile").json()["profile"] == "standard"


def test_an_owner_from_before_profiles_keeps_the_server_values(owner, monkeypatch):
    with session_scope() as s:  # an account that never chose: no row
        for row in s.scalars(select(AgentState).where(AgentState.key == profiles.KEY)):
            s.delete(row)
    view = owner.get("/app/profile").json()
    assert view["profile"] is None
    eff = {e["knob"]: (e["value"], e["source"]) for e in view["effective"]}
    assert eff == dict.fromkeys(KNOBS, (False, "server"))
    monkeypatch.setattr(get_settings(), "rubber_stamp_brake_enabled", True)  # the server's own switch still works
    assert effective("rubber_stamp_brake_enabled") is True


# --- resolution: the server can force a check on, a profile never switches one off ------------------------------------


def test_a_profile_never_switches_off_what_the_server_turned_on(owner, monkeypatch):
    choose(owner, "relaxed")
    assert effective("rubber_stamp_brake_enabled") is False
    monkeypatch.setattr(get_settings(), "rubber_stamp_brake_enabled", True)
    assert effective("rubber_stamp_brake_enabled") is True
    view = owner.get("/app/profile").json()
    assert {e["knob"]: e["source"] for e in view["effective"]}["rubber_stamp_brake_enabled"] == "operator"


# --- each profile, end to end, through the code that reads it -------------------------------------------------------


@pytest.mark.parametrize(
    ("name", "brake", "guard"), [("strict", True, True), ("standard", True, True), ("relaxed", False, False)]
)
def test_each_profile_drives_the_brake_and_the_outside_names_flag(owner, name, brake, guard):
    choose(owner, name)
    assert owner.get("/app/approvals/brake").status_code == (200 if brake else 404)
    assert footprint.enabled() is guard
    with session_scope() as s:
        d = decide(s, kind="message_someone_else", summary="Tell Zoltan Kovacs the plan is set", requester=sender())
        flagged = "names_outside_contacts" in (d.approval.payload if d.approval else {})
    assert flagged is guard


@pytest.mark.parametrize("name", list(PROFILES))
def test_every_profile_still_asks_before_a_side_effect(owner, name):
    """The floor: a profile removes extra checks, never the owner's yes."""
    choose(owner, name)
    with session_scope() as s:
        d = decide(s, kind="delete_memory", summary="forget the dentist", requester=sender())
        assert d.outcome == "approval" and d.approval is not None and d.approval.status == "pending"
        assert d.approval.bound_hash  # and what runs is bound to what was shown


def test_a_profile_never_opens_a_kind_the_operator_has_not(owner):
    """Creating accounts and posts stays the operator's choice (FOOTPRINT_GUARD_ENABLED), not the profile's."""
    choose(owner, "strict")
    with session_scope() as s:
        d = decide(s, kind="create_account", summary="sign up at example.org", requester=sender())
    assert d.outcome == "refused"
