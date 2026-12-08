# ci-module: software_factory
"""#735: the project list and the PRD review API behind the factory pages. What may be drafted, finalized or signed
is decided in code and the response says why not; another owner's project is a 404; the model only drafts text."""

from __future__ import annotations

import uuid

import pytest
from sqlalchemy import select

from superaide.brain.llm import FakeLLM
from superaide.brain.spend.budget import BudgetExceeded
from superaide.pipeline import Agent
from superaide.platform.db.session import get_engine, session_scope
from superaide.software_factory.models import ArtifactVersion
from superaide.software_factory.prd import DraftRequirement, DraftScenario, PrdDraft
from tests.api_support import OTHER, signup
from tests.software_factory.intake.test_intake import LINES, Script, cover, project  # noqa: F401
from tests.software_factory.intake.test_intake import script as _script  # noqa: F401

BASE = "/app/factory/projects"


class Drafter(Script):
    """The scripted model for both the interview and the PRD draft."""

    def __init__(self) -> None:
        super().__init__()
        self.draft: PrdDraft | None = None

    def __call__(self, purpose, system, messages, output_model):
        if output_model is PrdDraft:
            self.calls.append({"purpose": purpose, "messages": messages})
            if self.error:
                raise self.error
            return self.draft or PrdDraft()
        return super().__call__(purpose, system, messages, output_model)


@pytest.fixture
def script() -> Drafter:
    return Drafter()


@pytest.fixture
def agent(script, outbox, settings) -> Agent:
    return Agent(llm=FakeLLM(script), messengers=outbox, settings=settings)


def _req(title="Dispatch a job"):
    sc = DraftScenario(
        title="Assign", given=["a job"], when=["the dispatcher picks a driver"], then=["the driver is told"]
    )
    return DraftRequirement(title=title, description="The dispatcher assigns jobs. More text.", scenarios=[sc])


def _ready(owner, script, pid, **draft):
    cover(script, owner, pid)
    assert owner.post(f"{BASE}/{pid}/intake/confirm").status_code == 200
    script.draft = PrdDraft(requirements=[_req()], **draft)
    return owner.post(f"{BASE}/{pid}/prd/draft")


def test_a_project_without_a_prd_says_what_comes_first(owner, project):  # noqa: F811
    v = owner.get(f"{BASE}/{project}/prd").json()
    assert v["has_prd"] is False and v["intake_confirmed"] is False
    assert "Finish the interview" in v["draft_blocked_reason"]
    assert v["finalize_blocked_reason"] and v["baseline"]["state"] == "not_ready"
    assert owner.post(f"{BASE}/{project}/prd/draft").status_code == 409  # no draft before the client confirms


def test_draft_finalize_sign_with_ids_and_no_model_authority(owner, project, script):  # noqa: F811
    r = _ready(owner, script, project, open_questions=["Which mail account?"], assumptions=["Phones only"])
    assert r.status_code == 200, r.text
    v = r.json()
    assert [x["id"] for x in v["requirements"]] == ["R-001"] and v["questions"][0]["id"] == "Q-001"
    assert v["problems"]["markers"] == ["[NEEDS CLARIFICATION: Which mail account?]"] and v["open_questions"] == 1
    assert "1 question" in v["finalize_blocked_reason"] and v["approve_blocked_reason"]
    assert owner.post(f"{BASE}/{project}/prd/finalize").status_code == 409  # a marker remains
    assert owner.post(f"{BASE}/{project}/prd/questions/Q-001/answer", json={"answer": "  "}).status_code == 422
    v = owner.post(f"{BASE}/{project}/prd/questions/Q-001/answer", json={"answer": "The company mail"}).json()
    assert v["open_questions"] == 0 and v["finalize_blocked_reason"] == ""
    v = owner.post(f"{BASE}/{project}/prd/finalize").json()
    assert v["finalized"] is True and v["baseline"]["state"] == "awaiting" and v["approve_blocked_reason"] == ""
    assert "R-001 Dispatch a job" in v["client_view"]
    digest = v["baseline"]["content_hash"]
    ok = owner.post(f"{BASE}/{project}/approvals/prd-baseline", json={"decision": "approved", "content_hash": digest})
    assert ok.status_code == 200
    v = owner.get(f"{BASE}/{project}/prd").json()
    assert v["baseline"]["state"] == "approved" and v["baseline"]["approved_by_person_id"]
    # an edit after the signature makes it stale and the PRD must be finalized again
    v = owner.post(f"{BASE}/{project}/prd/requirements/R-001/retire", json={"reason": "out of scope"}).json()
    assert (
        v["baseline"]["state"] == "stale"
        and v["finalized"] is False
        and "changed after you signed" in v["approve_blocked_reason"]
    )
    assert v["requirements"][0]["status"] == "retired"


def test_a_draft_cannot_finalize_or_sign_and_a_made_up_id_is_refused(owner, project, script):  # noqa: F811
    r = _ready(owner, script, project)
    assert r.json()["finalized"] is False and r.json()["baseline"]["state"] == "not_ready"
    script.draft = PrdDraft(requirements=[DraftRequirement(id="R-099", title="Invented")])
    assert owner.post(f"{BASE}/{project}/prd/draft").status_code == 409
    assert owner.get(f"{BASE}/{project}/prd").json()["requirements"][0]["id"] == "R-001"
    bad = {"decision": "approved", "content_hash": "0" * 64}
    assert owner.post(f"{BASE}/{project}/approvals/prd-baseline", json=bad).status_code == 409


def test_a_refused_spend_pauses_the_draft_and_changes_nothing(owner, project, script):  # noqa: F811
    cover(script, owner, project)
    owner.post(f"{BASE}/{project}/intake/confirm")
    script.error = BudgetExceeded("The spending limit is reached.")
    v = owner.post(f"{BASE}/{project}/prd/draft").json()
    assert v["paused"] is True and "paused" in v["message"] and v["has_prd"] is False


def test_the_list_is_the_owners_newest_first_with_a_stage_and_pages(owner, script, other):  # noqa: F811
    names = [f"Project {i}" for i in range(5)]
    ids = [owner.post(BASE, json={"name": n}).json()["project_id"] for n in names]
    cover(script, owner, ids[0])
    owner.post(f"{BASE}/{ids[0]}/intake/confirm")
    first = owner.get(BASE, params={"limit": 2}).json()
    assert [p["name"] for p in first["items"]] == ["Project 4", "Project 3"] and first["has_more"] is True
    rest = owner.get(BASE, params={"limit": 10, "cursor": first["next_cursor"]}).json()
    assert [p["name"] for p in rest["items"]] == ["Project 2", "Project 1", "Project 0"]
    assert {p["project_id"]: p["stage"] for p in rest["items"]}[ids[0]] == "prd"
    assert {p["stage"] for p in first["items"]} == {"intake"}
    assert owner.get(BASE, params={"limit": 0}).status_code == 422
    assert owner.get(BASE, params={"cursor": "junk"}).status_code == 422
    assert other.get(BASE).status_code in (401, 403)  # an account that did not hire is not an owner


def test_the_list_page_seeks_the_agent_index_on_skewed_data(owner):
    """30 of this owner's projects among 6000 of other instances: the page seeks by instance through an index, never a seq scan."""
    from datetime import UTC, datetime, timedelta

    from superaide.app.accounts import owner as hired_owner
    from superaide.software_factory.models import Project

    me = uuid.UUID(owner.get("/app/me").json()["person"]["id"])
    with session_scope() as s:
        mine = hired_owner(s)
        now = datetime.now(UTC)

        def rows(agent_id, count, tag):
            return [
                {
                    "id": uuid.uuid4(),
                    "tenant_id": mine.tenant_id,
                    "agent_id": agent_id,
                    "owner_person_id": me,
                    "name": f"{tag} {i}",
                    "summary": "",
                    "state": "draft",
                    "created_at": now - timedelta(seconds=i),
                    "updated_at": now,
                }
                for i in range(count)
            ]

        s.bulk_insert_mappings(Project, rows(mine.agent_id, 30, "mine"))
        for _ in range(3):
            s.bulk_insert_mappings(Project, rows(uuid.uuid4(), 2000, "other"))
    with get_engine().begin() as c:
        c.exec_driver_sql("ANALYZE factory_project")
        plan = "\n".join(
            r[0]
            for r in c.exec_driver_sql(
                "EXPLAIN SELECT id FROM factory_project WHERE agent_id = %s AND owner_person_id = %s "
                "ORDER BY created_at DESC, id DESC LIMIT 26",
                (mine.agent_id, me),
            )
        )
    # the planner may seek by instance alone (30 rows to sort, an index or bitmap scan) or walk the sorted index; never a scan of every row
    assert (
        "on ix_factory_project_agent" in plan or "using ix_factory_project_agent" in plan and "Seq Scan" not in plan
    ), plan
    assert len(owner.get(BASE, params={"limit": 25}).json()["items"]) == 25


def test_another_owners_project_is_a_404_on_every_new_route(browser, owner, project, script):  # noqa: F811
    _ready(owner, script, project)
    stranger = browser()
    assert signup(stranger, **OTHER).status_code == 200
    assert stranger.post("/app/hire", json={"agent": "ava", "accepted_notice": True}).status_code == 200
    for method, path, body in (
        ("get", "prd", None),
        ("post", "prd/draft", {}),
        ("post", "prd/finalize", {}),
        ("post", "prd/questions/Q-001/answer", {"answer": "x"}),
        ("post", "prd/requirements/R-001/retire", {"reason": ""}),
    ):
        r = getattr(stranger, method)(f"{BASE}/{project}/{path}", **({"json": body} if body is not None else {}))
        assert r.status_code == 404, (path, r.status_code)
    assert stranger.get(BASE).json()["items"] == []
    with session_scope() as s:
        assert s.scalar(select(ArtifactVersion.id).limit(1)) is not None  # nothing of theirs was touched
