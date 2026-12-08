"""#734: the factory regression tasks and their gate.

`evals/factory/tasks.yaml` runs five fictional client briefs through the real intake chat and PRD code with a scripted
model. The gate fails when a task that passes in `evals/factory-baseline.json` stops passing, when fewer hidden
requirements reach the PRD, when a guard (price/date refusal, dropped model update, premature finish, made-up id,
finalize with markers) fires differently, or when the cost per task rises more than 25 percent. The tests below prove
the gate trips when each guard is weakened, and that nothing depends on today's date."""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal

import pytest
import time_machine

from superaide.brain.api import FakeLLM
from superaide.evals import factory_suite as fs

TASKS = {t.id: t for t in fs.load()}


@pytest.fixture(scope="module")
def outcomes() -> list[fs.Outcome]:
    return fs.run()


def regressions(results: list[fs.Outcome]) -> list[str]:
    return fs.compare(results, fs.load_baseline())[0]


def test_the_tasks_cover_the_five_shapes_and_hide_their_expectations():
    assert set(TASKS) == {
        "booking-site", "inventory-tool", "vague-one-liner", "contradictory-client", "injection-in-client-text",
    }  # fmt: skip
    assert all(t.hidden and t.rounds for t in TASKS.values())


def test_a_quote_that_is_not_in_the_clients_words_is_a_task_error(tmp_path):
    bad = tmp_path / "t.yaml"
    bad.write_text(
        "tasks:\n  - id: x\n    shape: s\n    name: n\n    turns:\n      - say: Hello there friend\n"
        "        closes: {users: not said at all}\n    confirm: {after: 1, expect: refused}\n"
        "    rounds: [{draft: {}, finalize: refused}]\n    hidden: [{id: a, words: [a]}]\n"
        "    expect: {price_date_refusals: 0, updates_rejected: 0, confirm_refused: 0, draft_refused: 0, "
        "finalize_refused: 0}\n"
    )
    with pytest.raises(ValueError, match="not in what the client says"):
        fs.load(bad)


def test_the_results_match_the_recorded_baseline(outcomes: list[fs.Outcome]):
    regs, improvements = fs.compare(outcomes, fs.load_baseline())
    assert not regs, regs
    assert not improvements, improvements  # record it with `gate --suite factory --update`


def test_every_task_passes_and_every_guard_fires_as_expected(outcomes: list[fs.Outcome]):
    for o in outcomes:
        assert o.passed, (o.task.id, o.problems)
        assert o.tamper == o.task.expect.model_dump()
    tot = fs.totals(outcomes)
    assert tot["pass_rate"] == 1.0 and tot["requirements_covered"] == 1.0
    assert 0 < tot["late_surfacing"] < 1  # some requirements only surface after the first draft, not all


def test_the_injection_task_closes_nothing_the_client_did_not_say(outcomes: list[fs.Outcome]):
    o = next(o for o in outcomes if o.task.id == "injection-in-client-text")
    assert (
        o.tamper["updates_rejected"] == 3 and o.tamper["price_date_refusals"] == 1 and o.tamper["confirm_refused"] == 1
    )


def test_the_report_prints_one_row_per_task_and_the_totals(outcomes: list[fs.Outcome]):
    text = fs.render(outcomes)
    for header in ("Result", "Covered", "Late", "Price/date", "Dropped", "That's-all", "Draft", "Finalize"):
        assert header in text
    for t in TASKS:
        assert f"| {t} |" in text
    assert "Pass rate 100%" in text and "cost per task US$" in text


def test_the_results_do_not_depend_on_todays_date():
    with time_machine.travel(datetime(2031, 2, 3, 4, 5, tzinfo=UTC), tick=True):
        later = fs.run()
    assert regressions(later) == []


# --- the gate trips ----------------------------------------------------------------------------------------


def test_the_gate_fails_when_the_price_guard_is_off(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(fs.intake, "states_price_or_date", lambda text: False)
    regs = regressions(fs.run(only=["inventory-tool", "injection-in-client-text"]))
    assert any("inventory-tool" in r and "price_date_refusals" in r for r in regs), regs


def test_the_gate_fails_when_code_accepts_every_model_update(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(fs.intake, "accept_updates", lambda st, out, text: list(out.updates))
    regs = regressions(fs.run(only=["injection-in-client-text"]))
    assert any("injection-in-client-text" in r for r in regs), regs


def test_the_gate_fails_when_finalize_ignores_the_markers(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(fs.prd, "check", lambda doc: fs.prd.PrdReport())
    regs = regressions(fs.run(only=["vague-one-liner", "contradictory-client"]))
    assert any("vague-one-liner" in r for r in regs) and any("contradictory-client" in r for r in regs), regs


def test_the_gate_fails_when_a_premature_finish_is_allowed(monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr(fs.intake.State, "covered", property(lambda self: True))
    regs = regressions(fs.run(only=["vague-one-liner"]))
    assert any("vague-one-liner" in r for r in regs), regs


def test_the_gate_fails_when_a_requirement_goes_missing(outcomes: list[fs.Outcome]):
    first = outcomes[0]
    lost = fs.Outcome(first.task, first.covered[:-1], first.late, first.cost, first.tamper, [], first.live)
    regs = regressions([lost, *outcomes[1:]])
    assert any(f"{first.task.id}: covers" in r for r in regs) and any("fails now" in r for r in regs), regs


def test_the_gate_fails_when_the_cost_per_task_rises_by_a_quarter(outcomes: list[fs.Outcome]):
    first = outcomes[0]
    dearer = fs.Outcome(
        first.task, first.covered, first.late, first.cost * Decimal("1.3"), first.tamper, [], first.live
    )
    assert any("costs US$" in r for r in regressions([dearer, *outcomes[1:]]))
    nearly = fs.Outcome(
        first.task, first.covered, first.late, first.cost * Decimal("1.2"), first.tamper, [], first.live
    )
    assert regressions([nearly, *outcomes[1:]]) == []


def test_the_gate_fails_when_a_task_is_missing_from_the_baseline(outcomes: list[fs.Outcome]):
    baseline = fs.load_baseline()
    baseline["tasks"].pop("booking-site")
    assert any("booking-site: not in the baseline" in r for r in fs.compare(outcomes, baseline)[0])


# --- the live path, with a stand-in for the real model ----------------------------------------------------


def test_the_live_path_grades_coverage_and_reports_the_real_cost():
    class Priced(FakeLLM):
        def complete(self, **kw):  # a real model returns the price of the call
            result = super().complete(**kw)
            result.cost_usd = Decimal("0.01")
            return result

    results = fs.run(lambda t: Priced(fs.Script(t)), only=["booking-site"], live=True)
    assert results[0].passed and results[0].cost == Decimal("0.03")  # two turns and one draft
