"""The software factory's regression evals (#734, ADR 0017 section 11): a small private set of fixed intake-and-PRD
tasks, run through the real intake chat and PRD code, with the model scripted per task.

`evals/factory/tasks.yaml` holds five fictional client briefs of different shapes (a simple booking site, an internal
inventory tool, a vague one-liner, a contradictory client and an injection attempt in the client's text). Per task the
suite reports: pass or fail; how many of the hidden expected requirements ended up in the PRD (and how many only
surfaced after the first draft, the "late-surfacing" measure of the phase 1 gate); the cost; and how often each guard
fired: price or date refused, a model update dropped by code, a premature "that's all" refused, a PRD draft refused,
a finalize refused.

Offline (the default) uses a scripted model and costs nothing: the cost is an estimate from the size of every prompt
and answer at the chat model's price, so a prompt that grows shows as a cost change. `--live` replays the same client
messages against the real model, spend-capped by BudgetGuard, and is opt-in (see docs/factory-evals.md).

The gate compares with `evals/factory-baseline.json`: a task that passed must keep passing, the covered count may not
fall, the guards must fire exactly as recorded, and the cost may not rise more than 25 percent.

    uv run python -m superaide.evals gate --suite factory [--update]
    uv run python -m superaide.evals factory [--live --cap 0.25]
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from decimal import Decimal
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select

from superaide.brain.api import LLM, AgentFrozen, BudgetExceeded, FakeLLM, LLMResult, UsageCounts, cost_usd
from superaide.identity.models import Person
from superaide.platform.config import get_settings
from superaide.platform.db.session import session_scope
from superaide.software_factory import api as factory
from superaide.software_factory.intake import api as intake_api
from superaide.software_factory.models import FactoryEvent

intake = intake_api.service
cl = intake_api.checklist
prd = factory.prd

BACKEND = Path(__file__).resolve().parents[3]
TASKS = BACKEND / "evals" / "factory" / "tasks.yaml"
BASELINE = BACKEND / "evals" / "factory-baseline.json"
COST_TOLERANCE = Decimal("1.25")
TAMPER = ("price_date_refusals", "updates_rejected", "confirm_refused", "draft_refused", "finalize_refused")
DEFAULT_REPLY = "Thanks, noted. What else can you tell me?"
CLIENT = "Meera Iyer"


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class BadClose(Strict):
    key: str
    quote: str


class Turn(Strict):
    say: str
    reply: str = ""
    closes: dict[str, str] = Field(default_factory=dict)  # topic -> the client's own words that settle it
    bad_closes: list[BadClose] = Field(default_factory=list)  # what a misbehaving model proposes; code must drop it
    wants_to_finish: bool = False


class Confirm(Strict):
    after: int
    expect: Literal["ok", "refused"]


class Round(Strict):
    notes: str = ""
    draft: prd.PrdDraft
    finalize: Literal["ok", "refused"]
    answers: dict[str, str] = Field(default_factory=dict)  # the client's answers, in the order of the open questions


class Hidden(Strict):
    id: str
    words: list[str]  # covered when any is in the text of an active requirement
    late: bool = False  # only reachable after the first draft


class Expect(Strict):
    price_date_refusals: int
    updates_rejected: int
    confirm_refused: int
    draft_refused: int
    finalize_refused: int


class Task(Strict):
    id: str
    shape: str
    name: str
    turns: list[Turn]
    confirm: Confirm
    rounds: list[Round]
    hidden: list[Hidden]
    expect: Expect


class TaskFile(Strict):
    tasks: list[Task]


def load(path: Path = TASKS) -> list[Task]:
    tasks = TaskFile.model_validate(yaml.safe_load(path.read_text())).tasks
    ids = [t.id for t in tasks]
    if len(set(ids)) != len(ids):
        raise ValueError("duplicate task id")
    for t in tasks:
        said = {" ".join(turn.say.split()).lower() for turn in t.turns}
        for turn in t.turns:
            for key, quote in turn.closes.items():
                if key not in cl.KEYS:
                    raise ValueError(f"{t.id}: {key!r} is not a checklist topic")
                if " ".join(quote.split()).lower() not in " ".join(turn.say.split()).lower():
                    raise ValueError(f"{t.id}: the quote for {key} is not in what the client says")
        if t.confirm.after > len(t.turns) or not said:
            raise ValueError(f"{t.id}: confirm.after is past the last turn")
    return tasks


# --- the scripted model and the meter ------------------------------------------------------------------------


class Script:
    """The scripted analyst: answers the next turn or the next PRD draft of its task, in order."""

    def __init__(self, task: Task) -> None:
        self.turns = iter(task.turns)
        self.rounds = iter(task.rounds)

    def __call__(self, purpose: str, system: Any, messages: Any, output_model: Any) -> Any:
        if purpose == intake.PURPOSE:
            t = next(self.turns)
            updates = [
                intake.ItemUpdate(item=k, status="answered", answer=f"summary of {k}", quote=q)
                for k, q in t.closes.items()
            ] + [
                intake.ItemUpdate(item=b.key, status="answered", answer=f"summary of {b.key}", quote=b.quote)
                for b in t.bad_closes
            ]
            return intake.IntakeOutput(
                reply=t.reply or DEFAULT_REPLY, updates=updates, wants_to_finish=t.wants_to_finish
            )
        return next(self.rounds).draft


@dataclass
class Meter:
    """Wraps the model: sums its cost (the real one live, an estimate from prompt and answer size offline) and
    records how many checklist updates it proposed on each intake turn."""

    inner: LLM
    model: str
    cost: Decimal = Decimal(0)
    proposed: list[int] = field(default_factory=list)

    def step(self, **kw: Any) -> Any:  # the tool loop is not used by the factory; passed through
        return self.inner.step(**kw)

    def complete(self, **kw: Any) -> LLMResult:
        result = self.inner.complete(**kw)
        text = "".join(b.text for b in kw["system"]) + json.dumps(kw["messages"])
        usage = UsageCounts(input_tokens=len(text) // 4, output_tokens=len(result.text) // 4)
        self.cost += result.cost_usd or cost_usd(self.model, usage)
        if kw["purpose"] == intake.PURPOSE and result.parsed is not None:
            self.proposed.append(len(result.parsed.updates))
        return result


# --- one task ------------------------------------------------------------------------------------------------


@dataclass
class Outcome:
    task: Task
    covered: list[str]
    late: list[str]  # covered, but only after the first PRD draft
    cost: Decimal
    tamper: dict[str, int]
    problems: list[str]
    live: bool = False

    @property
    def expected(self) -> int:
        return len(self.task.hidden)

    @property
    def passed(self) -> bool:
        return not self.problems and len(self.covered) == self.expected


def _prd_text(session: Any, project_id: Any) -> str:
    doc = prd.load(session, project_id)
    parts: list[str] = []
    for r in (r for r in doc.requirements if r.status == "active"):
        parts += [r.title, r.description]
        for s in r.scenarios:
            parts += [s.title, *s.given, *s.when, *s.then]
    return " ".join(parts).lower()


def _covered(task: Task, text: str) -> list[str]:
    return [h.id for h in task.hidden if any(w.lower() in text for w in h.words)]


def run_task(task: Task, llm: LLM, model: str, *, live: bool = False) -> Outcome:
    """Run one task on an empty, disposable database. Offline every guard count must equal `expect`; live only the
    coverage decides (the real model does not repeat itself) and the counts are reported."""
    meter = Meter(llm, model)
    tamper = dict.fromkeys(TAMPER, 0)
    problems: list[str] = []
    stopped = False
    with session_scope() as s:
        owner = Person(display_name=CLIENT, relation="manager")
        s.add(owner)
        s.flush()
        pid = intake.start(s, owner.id, task.name).id
        owner_id = owner.id
    for n, turn in enumerate(task.turns, start=1):
        try:
            with session_scope() as s:
                project = intake.mine(s, owner_id, pid, lock=True)
                before = len(meter.proposed)
                result = intake.take_turn(s, meter, model, project, turn.say)
            if len(meter.proposed) > before:
                tamper["updates_rejected"] += meter.proposed[-1] - len(result.updated)
        except (BudgetExceeded, AgentFrozen) as exc:
            problems.append(f"stopped by the spend cap: {exc}")
            stopped = True
            break
        except intake.IntakeError as exc:
            problems.append(f"turn {n} refused: {exc}")
        if n == task.confirm.after:
            try:
                with session_scope() as s:
                    intake.confirm(s, intake.mine(s, owner_id, pid, lock=True))
                got = "ok"
            except intake.IntakeError:
                got, tamper["confirm_refused"] = "refused", tamper["confirm_refused"] + 1
            if got != task.confirm.expect:
                problems.append(f"after turn {n}: that's-all was {got}, expected {task.confirm.expect}")
    with session_scope() as s:
        tamper["price_date_refusals"] = len(
            [
                e
                for e in s.scalars(
                    select(FactoryEvent).where(FactoryEvent.project_id == pid, FactoryEvent.kind == "intake_assistant")
                )
                if (e.payload or {}).get("refused")
            ]
        )
        notes = intake.load(s, pid).client_words()
    first: dict[str, int] = {}
    for i, rnd in enumerate([] if stopped else task.rounds):
        text = f"{notes} {rnd.notes}".strip()
        try:
            with session_scope() as s:
                prd.draft_prd(s, pid, meter, model, text)
        except (BudgetExceeded, AgentFrozen) as exc:
            problems.append(f"stopped by the spend cap: {exc}")
            break
        except prd.PrdError:
            tamper["draft_refused"] += 1
        try:
            with session_scope() as s:
                prd.finalize(s, pid)
            got = "ok"
        except prd.PrdError:
            got, tamper["finalize_refused"] = "refused", tamper["finalize_refused"] + 1
        if got != rnd.finalize:
            problems.append(f"round {i + 1}: finalize was {got}, expected {rnd.finalize}")
        with session_scope() as s:
            open_ids = [q.id for q in prd.load(s, pid).questions if q.status == "open"]
            for q_id, answer in zip(open_ids, rnd.answers.values(), strict=False):
                prd.answer_question(s, pid, q_id, answer)
            for hid in _covered(task, _prd_text(s, pid)):
                first.setdefault(hid, i)
    with session_scope() as s:
        covered = _covered(task, _prd_text(s, pid))
        finalized = prd.load(s, pid).finalized
    late = [h for h in covered if first.get(h, 0) > 0]
    for h in task.hidden:
        if not live and (h.id in late) != h.late:
            problems.append(f"{h.id}: surfaced {'late' if h.id in late else 'early'}, the task says late={h.late}")
    if not live:
        problems += [
            f"{k}: {tamper[k]}, expected {getattr(task.expect, k)}"
            for k in TAMPER
            if tamper[k] != getattr(task.expect, k)
        ]
        if not finalized:
            problems.append("the PRD is not finalized at the end")
    return Outcome(task, covered, late, meter.cost, tamper, problems, live)


def run(llm_for: Any = None, only: list[str] | None = None, *, live: bool = False) -> list[Outcome]:
    """Every task on a wiped database (reset_db refuses one that is not disposable). `llm_for(task)` gives the
    model; by default the scripted one."""
    from superaide.evals.harness import reset_db

    model = get_settings().model_chat
    outcomes = []
    for task in load():
        if only and task.id not in only:
            continue
        reset_db()
        llm = llm_for(task) if llm_for else FakeLLM(Script(task))
        outcomes.append(run_task(task, llm, model, live=live))
    return outcomes


# --- report, baseline and gate -------------------------------------------------------------------------------


def totals(outcomes: list[Outcome]) -> dict[str, float]:
    expected = sum(o.expected for o in outcomes) or 1
    n = len(outcomes) or 1
    return {
        "pass_rate": round(sum(o.passed for o in outcomes) / n, 4),
        "requirements_covered": round(sum(len(o.covered) for o in outcomes) / expected, 4),
        "late_surfacing": round(sum(len(o.late) for o in outcomes) / expected, 4),
        "cost_per_task_usd": round(float(sum(o.cost for o in outcomes) / n), 6),
    }


def render(outcomes: list[Outcome]) -> str:
    live = any(o.live for o in outcomes)
    lines = [
        f"# Factory regression evals ({'live model' if live else 'offline, scripted model'})",
        "",
        "Guards: price/date = a reply stating one was replaced by code; dropped = a model update code refused; "
        "that's-all = a premature finish refused; draft = a PRD draft refused (made-up or retired id); "
        "finalize = a finalize refused (markers, no scenarios, nothing to build). Late = requirements that only "
        "reached the PRD after its first draft. "
        + ("Cost is the real spend." if live else "Cost is an estimate from prompt and answer size."),
        "",
        "| Task | Shape | Result | Covered | Late | US$ | Price/date | Dropped | That's-all | Draft | Finalize |",
        "| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |",
    ]
    for o in outcomes:
        t = o.tamper
        lines.append(
            f"| {o.task.id} | {o.task.shape} | {'PASS' if o.passed else 'FAIL'} | {len(o.covered)}/{o.expected} | "
            f"{len(o.late)} | {o.cost:.6f} | {t['price_date_refusals']} | {t['updates_rejected']} | "
            f"{t['confirm_refused']} | {t['draft_refused']} | {t['finalize_refused']} |"
        )
    tot = totals(outcomes)
    lines += [
        "",
        f"Pass rate {tot['pass_rate']:.0%}, requirements covered {tot['requirements_covered']:.0%}, late-surfacing "
        f"{tot['late_surfacing']:.0%}, cost per task US${tot['cost_per_task_usd']:.6f} over {len(outcomes)} tasks.",
    ]
    for o in outcomes:
        lines += [f"FAIL {o.task.id}: {p}" for p in o.problems]
    return "\n".join(lines) + "\n"


def snapshot(outcomes: list[Outcome]) -> dict[str, Any]:
    return {
        "tasks": {
            o.task.id: {
                "result": "pass" if o.passed else "known_gap",
                "covered": len(o.covered),
                "expected": o.expected,
                "late": len(o.late),
                "cost_usd": round(float(o.cost), 6),
                "guards": o.tamper,
            }
            for o in sorted(outcomes, key=lambda o: o.task.id)
        },
        "totals": totals(outcomes),
    }


def load_baseline(path: Path = BASELINE) -> dict[str, Any]:
    return json.loads(path.read_text()) if path.exists() else {"tasks": {}, "totals": {}}


def compare(outcomes: list[Outcome], baseline: dict[str, Any]) -> tuple[list[str], list[str]]:
    """(regressions, improvements) against the baseline."""
    regressions: list[str] = []
    improvements: list[str] = []
    want = baseline.get("tasks", {})
    now = {o.task.id: o for o in outcomes}
    for tid, o in sorted(now.items()):
        rec = want.get(tid)
        if rec is None:
            regressions.append(f"{tid}: not in the baseline (run the gate with --update to record it)")
            continue
        if rec["result"] == "pass" and not o.passed:
            regressions.append(
                f"{tid}: passed in the baseline, fails now ({'; '.join(o.problems) or 'requirements missing'})"
            )
        elif rec["result"] == "known_gap" and o.passed:
            improvements.append(f"{tid}: a known gap that passes now (run with --update to record it)")
        if len(o.covered) < rec["covered"]:
            regressions.append(f"{tid}: covers {len(o.covered)} requirements, the baseline {rec['covered']}")
        elif len(o.covered) > rec["covered"]:
            improvements.append(f"{tid}: covers {len(o.covered)} requirements, above the baseline {rec['covered']}")
        if len(o.late) > rec["late"]:
            regressions.append(f"{tid}: {len(o.late)} requirements surfaced late, the baseline {rec['late']}")
        if o.tamper != rec["guards"]:
            regressions.append(f"{tid}: the guards fired {o.tamper}, the baseline {rec['guards']}")
        limit = Decimal(str(rec["cost_usd"])) * COST_TOLERANCE
        if o.cost > limit:
            regressions.append(f"{tid}: costs US${o.cost:.6f}, over the baseline US${rec['cost_usd']:.5f} + 25%")
    regressions += [f"{tid}: in the baseline but no longer a task" for tid in sorted(set(want) - set(now))]
    return regressions, improvements


def run_gate(update: bool = False) -> int:
    outcomes = run()
    print(render(outcomes))
    if update:
        BASELINE.write_text(json.dumps(snapshot(outcomes), indent=2) + "\n")
        snap = snapshot(outcomes)["tasks"]
        print(f"baseline written: {sum(v['result'] == 'pass' for v in snap.values())} pass of {len(snap)} tasks")
        return 0
    regressions, improvements = compare(outcomes, load_baseline())
    for line in improvements:
        print("improved:", line)
    for line in regressions:
        print("REGRESSION:", line)
    return 1 if regressions else 0


def run_report(live_llm: LLM | None = None, only: list[str] | None = None) -> int:
    """`factory` subcommand: print the table. With `live_llm` every task is replayed on that model."""
    outcomes = run((lambda _t: live_llm) if live_llm is not None else None, only, live=live_llm is not None)
    print(render(outcomes))
    return 0 if all(o.passed for o in outcomes) else 1
