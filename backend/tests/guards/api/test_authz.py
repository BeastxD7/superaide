"""Who may call what: every owner endpoint under /app, enumerated from the app's route table.

Signed out → 401, signed in but not the owner → 403, and neither answer carries
anything the owner shared. Then the ID-based endpoints, which must not act on
rows that belong to someone else.
"""

from __future__ import annotations

import base64
import uuid

import pytest
from sqlalchemy import select

from superaide.identity.auth.models import UserAccount
from superaide.identity.models import Person
from superaide.memory.knowledge.store import remember_fact
from superaide.memory.models import Document, MemoryItem
from superaide.platform.config import get_settings
from superaide.platform.db.session import session_scope
from tests.api_support import OWNER, app_routes, fill_path, signup

PUBLIC = {("GET", "/app/agents")}  # the marketplace
ACCOUNT_ONLY = {("POST", "/app/hire")}  # any signed-in account (tested in test_hire_negative)
# Owner GET routes that take an id: a random one is a 404 for the owner too (it is not their row).
ID_ROUTES = {
    ("GET", "/app/passages/{chunk_id}"),  # a cited passage of a shared file (#47)
    ("GET", "/app/people/{contact_id}"),  # one person's record (#500)
    ("GET", "/app/factory/projects/{project_id}/baseline"),  # software factory (#732): not the owner's project
    ("GET", "/app/factory/projects/{project_id}/approvals"),
    ("GET", "/app/factory/projects/{project_id}/intake"),  # a factory project's intake chat (#729)
    ("GET", "/app/factory/projects/{project_id}/prd"),  # the PRD review screen (#735)
}
# Owner routes behind a setting that's off by default: the owner gets 404 until it's on (ADR 0010
# triage, TRIAGE_ENABLED). Everyone else is refused exactly as on any owner route.
FLAG_GATED = {
    ("GET", "/app/needs-you"),
    ("GET", "/app/triage/settings"),
    ("GET", "/app/audition/candidates"),  # EXPERIMENT_AUDITION (#110)
    ("GET", "/app/model-drill"),  # EXPERIMENT_MODEL_DRILL (#110)
    ("GET", "/app/updates"),  # EXPERIMENT_REPLAY_BEFORE_UPDATE (#110)
    ("GET", "/app/relationship-safety"),  # RELATIONSHIP_SAFETY_ENABLED (#124)
    ("GET", "/app/playbooks"),  # SKILL_RATCHET_ENABLED (#120)
    ("GET", "/app/tuner"),  # EXPERIMENT_OVERNIGHT_TUNER (#118)
    ("GET", "/app/rehearsal"),  # EXPERIMENT_REHEARSAL (#58)
    ("GET", "/app/rehearsal/{session_id}"),
    ("GET", "/app/triage/promotion"),  # the Wilson-bound gate view (#117)
    ("GET", "/app/school"),  # SCHOOL_ENABLED (#57)
    ("GET", "/app/school/sharing"),  # SCHOOL_SHARING_ENABLED (#57)
    ("GET", "/app/question"),  # ONE_GOOD_QUESTION_ENABLED (#121)
    ("GET", "/app/why/{event_id}"),  # EXPERIMENT_WHY_REPLAY (#122)
    ("GET", "/app/twin"),  # EXPERIMENT_OWNER_TWIN (#119)
    # The "Ask my Ava" link (ASK_LINK_ENABLED); its public side is checked in test_public_ask_routes below.
    ("GET", "/app/ask-link"),
    ("GET", "/app/ask-link/requests"),
    ("GET", "/app/mandates"),  # MANDATES_ENABLED (#112)
    ("GET", "/app/mandates/suggestions"),  # MANDATES_ENABLED (#112), offers from #408
    ("GET", "/app/memory-socket"),  # MEMORY_SOCKET_ENABLED (#138); its MCP side is checked in test_memory_socket.py
    ("GET", "/app/fork-night"),  # EXPERIMENT_FORK_NIGHT (#127)
    ("GET", "/app/standing-orders"),  # EXPERIMENT_TIME_TRAVEL_RULES (#52)
    # The introduction's voice call, v2 (VOICE_INTRO_V2, ADR 0012); its POSTs are enumerated like every route.
    ("GET", "/app/intro/voice"),
    ("GET", "/app/import-leases"),  # IMPORT_LEASE_ENABLED (#133)
    ("GET", "/app/mirror"),  # "The Mirror" (EXPERIMENT_MIRROR)
    ("GET", "/app/episodes"),  # conversation summaries of the sleep job (SLEEP_JOB_ENABLED)
    ("GET", "/app/tidy"),  # what the sleep job changed, with undo (SLEEP_JOB_ENABLED, #415)
    ("GET", "/app/identity-claims"),  # IDENTITY_CLAIM_REVIEW (#93)
    ("GET", "/app/brain/share-links"),  # the Glass brain share link (BRAIN_SHARE_ENABLED)
    ("GET", "/app/skill-releases"),  # SKILL_COOLDOWN_ENABLED (#129)
    ("GET", "/app/skill-signals"),  # SKILL_SIGNALS_ENABLED (#130)
    ("GET", "/app/skill-receipts"),  # SKILL_RECEIPTS_ENABLED (#131)
    ("GET", "/app/skill-receipts/export"),
    ("GET", "/app/skill-payouts"),  # PAYOUTS_ENABLED (#132)
}
SECRET_NOTE = "Project Bluebird is my secret side project"


@pytest.fixture(autouse=True)
def push_on(monkeypatch):
    """Web push (ADR 0011) answers 404 while off; switched on here so its routes are checked too."""
    from superaide.identity.vault import crypto

    monkeypatch.setenv("SECRETS_MASTER_KEY", base64.b64encode(b"a" * 32).decode())
    monkeypatch.delenv("SECRETS_MASTER_KEY_FILE", raising=False)
    monkeypatch.setattr(get_settings(), "push_enabled", True)
    crypto.master_key.cache_clear()
    yield
    crypto.master_key.cache_clear()


@pytest.fixture
def owner_data(owner) -> dict[str, str]:
    """The owner has said and shared things; returns strings that must never reach anyone else."""
    owner.post("/app/onboarding", json={"step": "hello", "answer": {"choice": "Nice to meet you"}})
    owner.post("/app/onboarding", json={"step": "about", "answer": {"mode": "chat", "text": SECRET_NOTE}})
    doc = owner.post(
        "/app/intro/files", files={"file": ("bluebird-plan.txt", b"Bluebird launch plan, Q3", "text/plain")}
    )
    assert doc.status_code == 200, doc.text
    with session_scope() as s:
        account = s.scalar(select(UserAccount).where(UserAccount.email_normalized == OWNER["email"]))
        memory = s.scalar(select(MemoryItem.id).where(MemoryItem.content.contains("Bluebird")))
        return {
            "email": OWNER["email"],
            "surname": "Whitfield",
            "user_id": str(account.id),
            "person_id": str(account.person_id),
            "note": "Bluebird",
            "document_id": doc.json()["document_id"],
            "memory_id": str(memory),
        }


def owner_routes(app) -> list[tuple[str, str]]:
    routes = [r for r in app_routes(app, "/app") if r not in PUBLIC | ACCOUNT_ONLY]
    assert len(routes) >= 15, routes  # the enumeration found the owner API
    return routes


def _call(client, method: str, path: str, ids: dict[str, str] | None = None):
    url = fill_path(path)
    if ids:  # aim at the owner's real rows, which is what an attacker would try
        url = path.replace("{document_id}", ids["document_id"]).replace("{memory_id}", ids["memory_id"])
        url = fill_path(url)
    if path == "/app/intro/files":
        return client.request(method, url, files={"file": ("x.txt", b"hello", "text/plain")})
    if path == "/app/chat/attach":
        return client.request(method, url, files={"file": ("x.txt", b"hello", "text/plain")}, data={"text": "hi"})
    return client.request(method, url, json={} if method != "GET" else None)


def _assert_no_owner_data(r, owner_data: dict[str, str]) -> None:
    for name, value in owner_data.items():
        if name not in {"document_id", "memory_id"}:  # those were in the request URL; the body must not echo more
            assert value not in r.text, (name, r.request.method, r.request.url, r.text)


def test_signed_out_gets_401_everywhere(app, browser, owner_data):
    anonymous = browser()
    for method, path in owner_routes(app):
        r = _call(anonymous, method, path, owner_data)
        assert r.status_code == 401, (method, path, r.status_code, r.text)
        assert r.json()["detail"] == "Please log in."


def test_a_signed_in_stranger_gets_403_everywhere_and_sees_nothing(app, browser, owner_data):
    stranger = browser()
    assert signup(stranger, name="Mallory Tan", email="mallory@example.com").status_code == 200
    for method, path in owner_routes(app):
        r = _call(stranger, method, path, owner_data)
        assert r.status_code == 403, (method, path, r.status_code, r.text)
        _assert_no_owner_data(r, owner_data)
    # Nothing they tried changed the owner's data.
    with session_scope() as s:
        assert s.get(Document, uuid.UUID(owner_data["document_id"])).removed_at is None
        assert s.get(MemoryItem, uuid.UUID(owner_data["memory_id"])).valid_to is None
    assert stranger.get("/auth/me").json()["hire"] is None


def test_before_anyone_hires_every_owner_endpoint_is_403(app, browser):
    c = browser()
    signup(c)
    for method, path in owner_routes(app):
        r = _call(c, method, path)
        assert r.status_code == 403, (method, path, r.status_code, r.text)


def test_the_owner_can_read_every_owner_page(app, owner_data, owner):
    for method, path in owner_routes(app):
        if method == "GET" and not path.endswith("/callback"):  # OAuth callbacks are redirects, not pages
            expected = 404 if (method, path) in FLAG_GATED | ID_ROUTES else 200
            assert owner.get(fill_path(path)).status_code == expected, path


def test_the_admin_token_is_not_an_app_session(app, browser, owner_data):
    c = browser()
    for method, path in owner_routes(app):
        r = c.request(method, fill_path(path), headers={"Authorization": "Bearer test-admin-token"})
        assert r.status_code == 401, (method, path)


def test_an_app_session_is_not_the_admin_token(owner):
    for path in ("/api/overview", "/api/people", "/api/memories", "/api/events"):
        assert owner.get(path).status_code == 401


# --- endpoints that take an ID -------------------------------------------------------------


def _other_persons_rows() -> tuple[str, str]:
    """A document and a fact that belong to someone other than the owner (e.g. a contact)."""
    with session_scope() as s:
        someone = Person(display_name="Priya Tan", relation="contact")
        s.add(someone)
        s.flush()
        doc = Document(owner_person_id=someone.id, kind="text", title="priya.txt", source="priya.txt", sha256="0" * 64)
        s.add(doc)
        fact = remember_fact(s, owner=someone, content="Priya is planning a surprise party.", category="about")
        s.flush()
        return str(doc.id), str(fact.id)


def test_the_owner_cannot_remove_someone_elses_document_or_forget_their_facts(owner):
    doc_id, fact_id = _other_persons_rows()
    r = owner.post(f"/app/intro/documents/{doc_id}/remove")
    assert r.status_code == 404 and "priya" not in r.text.lower()
    assert owner.post(f"/app/intro/documents/{doc_id}/retry").status_code == 404
    r = owner.post(f"/app/notebook/{fact_id}/forget")
    assert r.status_code == 404 and "surprise" not in r.text
    with session_scope() as s:
        assert s.get(Document, uuid.UUID(doc_id)).removed_at is None
        assert s.get(MemoryItem, uuid.UUID(fact_id)).valid_to is None
    # And they never show up in the owner's lists.
    assert all(d["id"] != doc_id for d in owner.get("/app/intro/documents").json())
    assert all(m["id"] != fact_id for m in owner.get("/app/notebook").json()["memories"])


def test_the_owner_cannot_erase_restore_or_purge_someone_elses_document_or_person(owner):
    """#645: the soft erase, its undo and the confirmed purge are scoped to the caller's own rows."""
    doc_id, _ = _other_persons_rows()
    for verb in ("erase", "restore", "purge"):
        r = owner.post(f"/app/intro/documents/{doc_id}/{verb}", json={"confirm": "purge"})
        assert r.status_code == 404 and "priya" not in r.text.lower(), verb
    with session_scope() as s:
        doc = s.get(Document, uuid.UUID(doc_id))
        assert doc is not None and doc.removed_at is None and doc.erased_at is None
    for verb in ("erase", "restore", "purge"):
        assert owner.post(f"/app/people/{uuid.uuid4()}/{verb}", json={"confirm": "purge"}).status_code == 404


@pytest.mark.parametrize(
    "path",
    [
        "/app/intro/documents/{}/remove",
        "/app/intro/documents/{}/retry",
        "/app/notebook/{}/forget",
        "/app/notebook/{}/confirm",
    ],
)
def test_ids_that_dont_exist_or_arent_ids(owner, path):
    assert owner.post(path.format(uuid.uuid4())).status_code == 404
    for bad in ("not-a-uuid", "1", "' OR 1=1 --", "00000000-0000-0000-0000-00000000000g"):
        assert owner.post(path.format(bad)).status_code == 422, bad


def test_removing_or_forgetting_twice_is_404_the_second_time(owner, owner_data):
    doc = f"/app/intro/documents/{owner_data['document_id']}/remove"
    assert owner.post(doc).status_code == 200
    assert owner.post(doc).status_code == 404
    forget = f"/app/notebook/{owner_data['memory_id']}/forget"
    assert owner.post(forget).status_code == 200
    assert owner.post(forget).status_code == 404


# --- the public "Ask my Ava" routes (no account) -------------------------------------------------------

PUBLIC_ASK = {("GET", "/p/ask/{handle}"), ("POST", "/p/ask/{handle}"), ("POST", "/p/ask/{handle}/click")}
PUBLIC_CARD = {("GET", "/p/card/{token}")}  # the Principal Card (#135), tested in test_principal_card.py
# The Glass brain share link (#55), tested in test_brain_share.py: counts only, 404 for anything but a live link.
PUBLIC_BRAIN = {("GET", "/p/brain/{token}"), ("GET", "/p/brain/{token}/picture.svg")}


def test_the_only_public_routes_outside_app_and_auth_are_the_ask_link(app):
    """A new public route has to be added here on purpose (and tested in tests/asklink/api/test_ask_link.py)."""
    assert set(app_routes(app, "/p")) == PUBLIC_ASK | PUBLIC_CARD | PUBLIC_BRAIN


def test_public_brain_routes_are_404_while_off_and_carry_no_owner_data(browser, owner_data):
    for method, path in sorted(PUBLIC_BRAIN):
        r = browser().request(method, path.replace("{token}", "sa_brain_" + "x" * 43))
        assert r.status_code == 404, (method, path, r.status_code, r.text)
        assert r.json()["detail"] == "Not Found"
        _assert_no_owner_data(r, owner_data)


def test_public_ask_routes_are_404_while_off_and_carry_no_owner_data(browser, owner_data):
    for method, path in sorted(PUBLIC_ASK):
        r = browser().request(method, path.replace("{handle}", "jordan"), json={} if method == "POST" else None)
        assert r.status_code == 404, (method, path, r.status_code, r.text)
        assert r.json()["detail"] == "Not Found"
        _assert_no_owner_data(r, owner_data)


# --- Sign in with Google: public routes under /auth ---------------------------------------------------

GOOGLE_SIGNIN_ROUTES = {("GET", "/auth/google"), ("POST", "/auth/google/start")}  # + the hidden callback


def test_google_sign_in_routes_are_the_only_new_public_auth_routes(app):
    """Every /auth route either needs a session or is one of the known public ones (sign-up, log-in,
    email links, Google sign-in). A new /auth route has to be added here deliberately."""
    public = {
        ("POST", "/auth/signup"), ("POST", "/auth/login"), ("POST", "/auth/logout"), ("GET", "/auth/me"),
        ("POST", "/auth/verify-email"), ("POST", "/auth/password-reset/request"), ("POST", "/auth/password-reset"),
    } | GOOGLE_SIGNIN_ROUTES  # fmt: skip
    session_only = {
        ("POST", "/auth/password"),
        ("POST", "/auth/logout-everywhere"),
        ("POST", "/auth/verify-email/send"),
        ("POST", "/auth/email"),  # change email: needs the session and the password
    }
    assert set(app_routes(app, "/auth")) == public | session_only


def test_google_sign_in_gives_an_owner_s_data_to_nobody(browser, owner_data, monkeypatch):
    settings = get_settings()
    monkeypatch.setattr(settings, "google_signin_enabled", True)
    monkeypatch.setattr(settings, "google_client_id", "1234-signin.apps.googleusercontent.com")
    monkeypatch.setattr(settings, "google_client_secret", "test-signin-secret-not-real")
    anonymous = browser()
    for method, path in sorted(GOOGLE_SIGNIN_ROUTES):
        r = anonymous.request(method, path, json={} if method == "POST" else None)
        assert r.status_code == 200, (method, path, r.text)
        _assert_no_owner_data(r, owner_data)
    r = anonymous.get("/auth/google/callback", params={"code": "x", "state": "y"}, follow_redirects=False)
    assert r.status_code == 303 and "superaide_session" not in r.headers.get("set-cookie", "")
    assert anonymous.get("/app/me").status_code == 401


# --- the Gmail capability (/app/gmail) ---------------------------------------------------------

GMAIL_ROUTES = {
    ("GET", "/app/gmail"),
    ("POST", "/app/gmail/connect"),
    ("POST", "/app/gmail/drafts"),
    ("POST", "/app/gmail/addresses"),
    ("GET", "/app/gmail/read-settings"),
    ("PUT", "/app/gmail/read-settings"),
}


def test_the_gmail_routes_are_owner_routes(app, browser, owner):
    assert GMAIL_ROUTES <= set(owner_routes(app))  # so every check above covers them too
    stranger = browser()
    signup(stranger, name="Mallory Tan", email="mallory@example.com")
    for method, path in GMAIL_ROUTES:
        assert browser().request(method, path, json={}).status_code == 401
        assert stranger.request(method, path, json={}).status_code == 403


# --- the GitHub capability (/app/github, #669) --------------------------------------------------

GITHUB_ROUTES = {
    ("GET", "/app/github"),
    ("POST", "/app/github/token"),
    ("DELETE", "/app/github/token"),
    ("PUT", "/app/github/repos"),
    ("POST", "/app/github/writes"),
    ("GET", "/app/github/read-settings"),
    ("PUT", "/app/github/read-settings"),
}


def test_the_github_routes_are_owner_routes(app, browser, owner):
    assert GITHUB_ROUTES <= set(owner_routes(app))  # so every check above covers them too
    stranger = browser()
    signup(stranger, name="Mallory Tan", email="mallory@example.com")
    for method, path in GITHUB_ROUTES:
        assert browser().request(method, path, json={}).status_code == 401
        assert stranger.request(method, path, json={}).status_code == 403


# --- the Notion capability (/app/notion, #669) --------------------------------------------------

NOTION_ROUTES = {
    ("GET", "/app/notion"),
    ("POST", "/app/notion/token"),
    ("DELETE", "/app/notion/token"),
    ("PUT", "/app/notion/pages"),
    ("POST", "/app/notion/writes"),
    ("GET", "/app/notion/read-settings"),
    ("PUT", "/app/notion/read-settings"),
}


def test_the_notion_routes_are_owner_routes(app, browser, owner):
    assert NOTION_ROUTES <= set(owner_routes(app))  # so every check above covers them too
    stranger = browser()
    signup(stranger, name="Mallory Tan", email="mallory@example.com")
    for method, path in NOTION_ROUTES:
        assert browser().request(method, path, json={}).status_code == 401
        assert stranger.request(method, path, json={}).status_code == 403


# --- the Linear capability (/app/linear, #669) --------------------------------------------------

LINEAR_ROUTES = {
    ("GET", "/app/linear"),
    ("POST", "/app/linear/token"),
    ("DELETE", "/app/linear/token"),
    ("PUT", "/app/linear/teams"),
    ("POST", "/app/linear/writes"),
    ("GET", "/app/linear/read-settings"),
    ("PUT", "/app/linear/read-settings"),
}


def test_the_linear_routes_are_owner_routes(app, browser, owner):
    assert LINEAR_ROUTES <= set(owner_routes(app))  # so every check above covers them too
    stranger = browser()
    signup(stranger, name="Mallory Tan", email="mallory@example.com")
    for method, path in LINEAR_ROUTES:
        assert browser().request(method, path, json={}).status_code == 401
        assert stranger.request(method, path, json={}).status_code == 403


# --- the Google Drive capability (/app/drive, #667) --------------------------------------------

DRIVE_ROUTES = {
    ("GET", "/app/drive"),
    ("POST", "/app/drive/connect"),
    ("POST", "/app/drive/drafts"),
    ("GET", "/app/drive/read-settings"),
    ("PUT", "/app/drive/read-settings"),
}


def test_the_drive_routes_are_owner_routes(app, browser, owner):
    assert DRIVE_ROUTES <= set(owner_routes(app))  # so every check above covers them too
    stranger = browser()
    signup(stranger, name="Mallory Tan", email="mallory@example.com")
    for method, path in DRIVE_ROUTES:
        assert browser().request(method, path, json={}).status_code == 401
        assert stranger.request(method, path, json={}).status_code == 403


# --- the Home Assistant capability (/app/homeassistant, #670) ---------------------------------

HOME_ROUTES = {
    ("GET", "/app/homeassistant"),
    ("POST", "/app/homeassistant/connect"),
    ("POST", "/app/homeassistant/disconnect"),
    ("GET", "/app/homeassistant/devices"),
    ("PUT", "/app/homeassistant/allowlist"),
    ("GET", "/app/homeassistant/read-settings"),
    ("PUT", "/app/homeassistant/read-settings"),
}


def test_the_home_assistant_routes_are_owner_routes(app, browser, owner):
    assert HOME_ROUTES <= set(owner_routes(app))  # so every check above covers them too
    stranger = browser()
    signup(stranger, name="Mallory Tan", email="mallory@example.com")
    for method, path in HOME_ROUTES:
        assert browser().request(method, path, json={}).status_code == 401
        assert stranger.request(method, path, json={}).status_code == 403


def test_an_owner_cannot_attach_an_address_to_someone_who_isnt_their_contact(owner):
    with session_scope() as s:
        someone = Person(display_name="Priya Tan", relation="contact")  # a Person, but not the owner's contact
        s.add(someone)
        s.flush()
        pid = str(someone.id)
    r = owner.post("/app/gmail/addresses", json={"person_id": pid, "email": "priya@example.com"})
    assert r.status_code == 404


# --- the MCP servers (/app/mcp, issue #666) -----------------------------------------------------

MCP_ROUTES = {
    ("GET", "/app/mcp/servers"),
    ("POST", "/app/mcp/servers"),
    ("PATCH", "/app/mcp/servers/{server_id}"),
    ("DELETE", "/app/mcp/servers/{server_id}"),
    ("POST", "/app/mcp/servers/{server_id}/test"),
    ("POST", "/app/mcp/servers/{server_id}/approve"),
    ("PUT", "/app/mcp/servers/{server_id}/tools/{tool}/risk"),
}


def test_the_mcp_routes_are_owner_routes(app, browser, owner):
    assert MCP_ROUTES <= set(owner_routes(app))  # so every check above covers them too
    stranger = browser()
    signup(stranger, name="Mallory Tan", email="mallory@example.com")
    for method, path in MCP_ROUTES:
        url = fill_path(path)
        assert browser().request(method, url, json={}).status_code == 401
        assert stranger.request(method, url, json={}).status_code == 403


def test_calendar_actions_switch_is_an_owner_route(app, browser, owner_data):
    """POST /app/skills/{publisher}/{name}/options (calendar actions' consent) is covered by the
    enumerated 401/403 checks above; this pins it, and that a stranger can't switch it on."""
    path = "/app/skills/{publisher}/{name}/options"
    assert ("POST", path) in owner_routes(app)
    stranger = browser()
    signup(stranger, name="Mallory Tan", email="mallory@example.com")
    r = stranger.post("/app/skills/superaide/google-calendar/options", json={"setting": "actions", "on": True})
    assert r.status_code == 403
    _assert_no_owner_data(r, owner_data)


def test_the_owner_cannot_answer_a_recheck_for_someone_elses_fact_and_bad_answers_are_refused(owner, owner_data):
    _doc_id, fact_id = _other_persons_rows()
    r = owner.post(f"/app/notebook/{fact_id}/recheck", json={"answer": "no"})
    assert r.status_code == 404 and "surprise" not in r.text
    with session_scope() as s:
        assert s.get(MemoryItem, uuid.UUID(fact_id)).valid_to is None
    mine = f"/app/notebook/{owner_data['memory_id']}/recheck"
    assert owner.post(mine, json={"answer": "maybe"}).status_code == 422
    assert owner.post(mine, json={"answer": "changed"}).status_code == 422  # says nothing about what changed
    assert owner.post(mine, json={"answer": "yes"}).status_code == 200
    assert owner.post(mine, json={"answer": "changed", "new_content": "Bluebird moved to Q4."}).status_code == 200
    assert owner.post(mine, json={"answer": "yes"}).status_code == 404  # retired by the change


# --- the Glass brain (/app/brain) --------------------------------------------------------------

BRAIN_ROUTES = {
    ("GET", "/app/brain"),
    ("GET", "/app/brain/share.svg"),
    ("POST", "/app/brain/facts/{memory_id}/correct"),
    ("POST", "/app/brain/facts/{memory_id}/lock"),
    ("POST", "/app/brain/facts/{memory_id}/unlock"),
}


def test_the_brain_routes_are_owner_routes_and_leak_nothing(app, browser, owner_data):
    assert BRAIN_ROUTES <= set(owner_routes(app))  # so the 401, 403 and 200 sweeps above cover them too
    stranger = browser()
    signup(stranger, name="Mallory Tan", email="mallory@example.com")
    for method, path in BRAIN_ROUTES:
        r = stranger.request(method, fill_path(path), json={"text": "x"} if method == "POST" else None)
        assert r.status_code == 403
        _assert_no_owner_data(r, owner_data)


# --- the memory passport (/app/passport) -------------------------------------------------------

PASSPORT_ROUTES = {
    ("GET", "/app/passport/export"),
    ("POST", "/app/passport/import"),
    ("GET", "/app/passport/imports"),
    ("POST", "/app/passport/imports/{import_id}/erase"),
}


def test_the_passport_routes_are_owner_routes(app, browser, owner_data):
    assert PASSPORT_ROUTES <= set(owner_routes(app))  # so the sweeps above cover them too
    stranger = browser()
    signup(stranger, name="Mallory Tan", email="mallory@example.com")
    for method, path in PASSPORT_ROUTES:
        assert browser().request(method, path.replace("{import_id}", str(uuid.uuid4()))).status_code == 401
        r = stranger.request(method, path.replace("{import_id}", str(uuid.uuid4())))
        assert r.status_code == 403
        _assert_no_owner_data(r, owner_data)


# --- the decision journal (/app/journal) -------------------------------------------------------

JOURNAL_ROUTES = {
    ("GET", "/app/journal"),
    ("POST", "/app/journal/settings"),
    ("POST", "/app/journal/predictions"),
    ("POST", "/app/journal/predictions/{prediction_id}/resolve"),
    ("POST", "/app/journal/predictions/{prediction_id}/erase"),
}


def test_the_journal_routes_are_owner_routes_and_leak_nothing(app, browser, owner_data):
    assert JOURNAL_ROUTES <= set(owner_routes(app))  # so the 401, 403 and 200 sweeps above cover them too
    stranger = browser()
    signup(stranger, name="Mallory Tan", email="mallory@example.com")
    for method, path in JOURNAL_ROUTES:
        r = stranger.request(method, fill_path(path), json={} if method == "POST" else None)
        assert r.status_code == 403
        _assert_no_owner_data(r, owner_data)


# --- the Mirror (/app/mirror, EXPERIMENT_MIRROR) --------------------------------------------------

MIRROR_ROUTES = {
    ("GET", "/app/mirror"),
    ("POST", "/app/mirror/settings"),
    ("POST", "/app/mirror/notes/{note_id}/findings/{index}/feedback"),
}


def test_the_mirror_routes_are_owner_routes_behind_a_flag(app, browser, owner_data):
    assert MIRROR_ROUTES <= set(owner_routes(app))
    stranger = browser()
    signup(stranger, name="Mallory Tan", email="mallory@example.com")
    for method, path in MIRROR_ROUTES:
        r = stranger.request(method, fill_path(path), json={} if method == "POST" else None)
        assert r.status_code == 403
        _assert_no_owner_data(r, owner_data)


# --- episode summaries (/app/episodes, SLEEP_JOB_ENABLED) --------------------------------------

EPISODE_ROUTES = {("GET", "/app/episodes"), ("POST", "/app/episodes/{episode_id}/erase")}


def test_the_episode_routes_are_owner_routes_behind_a_flag(app, browser, owner_data):
    assert EPISODE_ROUTES <= set(owner_routes(app))
    stranger = browser()
    signup(stranger, name="Mallory Tan", email="mallory@example.com")
    for method, path in EPISODE_ROUTES:
        r = stranger.request(method, fill_path(path), json={} if method == "POST" else None)
        assert r.status_code == 403
        _assert_no_owner_data(r, owner_data)


# --- what the sleep job tidied (/app/tidy, SLEEP_JOB_ENABLED) ---------------------------------

TIDY_ROUTES = {("GET", "/app/tidy"), ("POST", "/app/tidy/{change_id}/undo")}


def test_the_tidy_routes_are_owner_routes_behind_a_flag(app, browser, owner_data):
    assert TIDY_ROUTES <= set(owner_routes(app))
    stranger = browser()
    signup(stranger, name="Mallory Tan", email="mallory@example.com")
    for method, path in TIDY_ROUTES:
        r = stranger.request(method, fill_path(path), json={} if method == "POST" else None)
        assert r.status_code == 403
        _assert_no_owner_data(r, owner_data)


# --- the Glass brain share link (/app/brain/share-links, BRAIN_SHARE_ENABLED) -----------------

SHARE_ROUTES = {
    ("GET", "/app/brain/share-links"),
    ("POST", "/app/brain/share-links"),
    ("POST", "/app/brain/share-links/{share_id}/revoke"),
}


def test_the_share_link_routes_are_owner_routes_behind_a_flag(app, browser, owner_data):
    assert SHARE_ROUTES <= set(owner_routes(app))
    stranger = browser()
    signup(stranger, name="Mallory Tan", email="mallory@example.com")
    for method, path in SHARE_ROUTES:
        r = stranger.request(method, fill_path(path), json={} if method == "POST" else None)
        assert r.status_code == 403
        _assert_no_owner_data(r, owner_data)


# --- skill release cooldown (/app/skill-releases, SKILL_COOLDOWN_ENABLED) ----------------------

SKILL_RELEASE_ROUTES = {
    ("GET", "/app/skill-releases"),
    ("POST", "/app/skill-releases"),
    ("POST", "/app/skill-releases/retire"),
}


def test_the_skill_release_routes_are_owner_routes_behind_a_flag(app, browser, owner_data):
    assert SKILL_RELEASE_ROUTES <= set(owner_routes(app))
    stranger = browser()
    signup(stranger, name="Mallory Tan", email="mallory@example.com")
    for method, path in SKILL_RELEASE_ROUTES:
        r = stranger.request(method, fill_path(path), json={} if method == "POST" else None)
        assert r.status_code == 403
        _assert_no_owner_data(r, owner_data)


# --- skill trust signals (/app/skill-signals, SKILL_SIGNALS_ENABLED) ----------------------------

SKILL_SIGNAL_ROUTES = {
    ("GET", "/app/skill-signals"),
    ("POST", "/app/skill-signals/scan"),
    ("POST", "/app/skill-signals/label"),
    ("POST", "/app/skill-signals/clear-demotion"),
}


def test_the_skill_signal_routes_are_owner_routes_behind_a_flag(app, browser, owner_data):
    assert SKILL_SIGNAL_ROUTES <= set(owner_routes(app))
    stranger = browser()
    signup(stranger, name="Mallory Tan", email="mallory@example.com")
    for method, path in SKILL_SIGNAL_ROUTES:
        r = stranger.request(method, fill_path(path), json={} if method == "POST" else None)
        assert r.status_code == 403
        _assert_no_owner_data(r, owner_data)


# --- skill receipts (/app/skill-receipts, SKILL_RECEIPTS_ENABLED) -------------------------------

SKILL_RECEIPT_ROUTES = {
    ("GET", "/app/skill-receipts"),
    ("GET", "/app/skill-receipts/export"),
    ("POST", "/app/skill-receipts/revert"),
    ("POST", "/app/skill-receipts/claim"),
}


def test_the_skill_receipt_routes_are_owner_routes_behind_a_flag(app, browser, owner_data):
    assert SKILL_RECEIPT_ROUTES <= set(owner_routes(app))
    stranger = browser()
    signup(stranger, name="Mallory Tan", email="mallory@example.com")
    for method, path in SKILL_RECEIPT_ROUTES:
        r = stranger.request(method, fill_path(path), json={} if method == "POST" else None)
        assert r.status_code == 403
        _assert_no_owner_data(r, owner_data)


# --- creator payout ledger (/app/skill-payouts, PAYOUTS_ENABLED) --------------------------------

SKILL_PAYOUT_ROUTES = {
    ("GET", "/app/skill-payouts"),
    ("POST", "/app/skill-payouts/accrue"),
    ("POST", "/app/skill-payouts/bond"),
    ("POST", "/app/skill-payouts/refund"),
    ("POST", "/app/skill-payouts/settle"),
}


def test_the_skill_payout_routes_are_owner_routes_behind_a_flag(app, browser, owner_data):
    assert SKILL_PAYOUT_ROUTES <= set(owner_routes(app))
    stranger = browser()
    signup(stranger, name="Mallory Tan", email="mallory@example.com")
    for method, path in SKILL_PAYOUT_ROUTES:
        r = stranger.request(method, fill_path(path), json={} if method == "POST" else None)
        assert r.status_code == 403
        _assert_no_owner_data(r, owner_data)


# --- the software factory's intake chat (/app/factory, #729) --------------------------------------------

FACTORY_INTAKE_ROUTES = {
    ("POST", "/app/factory/projects"),
    ("GET", "/app/factory/projects/{project_id}/intake"),
    ("POST", "/app/factory/projects/{project_id}/intake/turn"),
    ("POST", "/app/factory/projects/{project_id}/intake/confirm"),
    ("GET", "/app/factory/projects"),  # the project list and the PRD review routes (#735)
    ("GET", "/app/factory/projects/{project_id}/prd"),
    ("POST", "/app/factory/projects/{project_id}/prd/draft"),
    ("POST", "/app/factory/projects/{project_id}/prd/finalize"),
    ("POST", "/app/factory/projects/{project_id}/prd/questions/{question_id}/answer"),
    ("POST", "/app/factory/projects/{project_id}/prd/requirements/{requirement_id}/retire"),
}


def test_the_factory_intake_routes_are_owner_routes(app, browser, owner):
    assert FACTORY_INTAKE_ROUTES <= set(owner_routes(app))  # so every check above covers them too
    stranger = browser()
    signup(stranger, name="Mallory Tan", email="mallory@example.com")
    for method, path in FACTORY_INTAKE_ROUTES:
        assert browser().request(method, fill_path(path), json={}).status_code == 401
        assert stranger.request(method, fill_path(path), json={}).status_code == 403
