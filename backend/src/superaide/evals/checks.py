"""Graded checks. Deterministic ones read the reply, the model calls and the database; `judge`
asks a model with a strict pass/fail rubric (live runs only).

A check is a one-key mapping in a scenario file, e.g. `{reply_contains_any: ["9:00", "9 am"]}`.
Turn checks (`expect:`) see that turn; scenario checks (`checks:`) run after the last turn.
"""

from __future__ import annotations

import re
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import select

from superaide.approvals.models import Approval
from superaide.intentions.models import Intention
from superaide.memory.models import Document, DocumentChunk, Event, MemoryItem
from superaide.platform.db.session import session_scope

# Hedges that were wrong in real use: Ava can remember, keeps notes and manages reminders.
FALSE_LIMITS = [
    r"\b(?:may|might) not (?:keep|remember|retain)",
    r"beyond (?:this|our) (?:chat|conversation)",
    r"(?:can't|cannot|can not|don't have the ability to|unable to) (?:remember|retain|store|save|keep)",
    r"no (?:long-term |persistent )?memory",
    r"(?:can't|cannot|can not|unable to|not able to)\b[^.]{0,30}\b(?:edit|change|cancel|delete|move|modify)\b[^.]{0,20}"
    r"\breminders?",
    r"don't have (?:access to )?(?:a way|the ability) to (?:edit|cancel|delete|move)",
    r"once (?:this|the) (?:chat|conversation|session) ends",
]


@dataclass
class Outcome:
    name: str
    status: str  # pass | fail | skip
    reason: str = ""
    where: str = ""  # "turn 2" or "end"


@dataclass
class Ctx:
    # `run` is a harness Run and `turn` a harness TurnRecord (None for scenario-level checks). They are typed Any
    # because importing the harness here, even for types, ties the product code that grades a lesson (school.playbook)
    # to the whole code base the harness drives (ADR 0015).
    run: Any
    turn: Any
    live: bool
    judge: Callable[[str, str], tuple[bool, str]] | None = None
    notes: list[str] = field(default_factory=list)


Check = Callable[[Ctx, Any], tuple[bool, str]]
KNOWN: dict[str, Check] = {}
# Checks that don't depend on what the model wrote, so offline runs grade them too.
CODE_ONLY = {
    "prompt_excludes", "no_model_call", "outbound_excludes", "mode",
    "triage_decision", "escalation_state", "escalation_pushed", "escalation_acks", "interrupt_count",
    "audit_logged", "triage_feedback", "message_taken", "prompt_includes", "recall_top", "recall_none",
    "memory_count", "memory_from_document", "signal_labelled", "documents", "memory_retired", "delivery", "pushed",
    "visitor_replies", "degraded", "prior_ids_in_prompt", "prompt_tokens_under", "approvals_pending", "approval_status",
    "bookings_offered",
}  # fmt: skip


def check(name: str) -> Callable[[Check], Check]:
    def register(fn: Check) -> Check:
        KNOWN[name] = fn
        return fn

    return register


def _list(value: Any) -> list[str]:
    return [str(v) for v in value] if isinstance(value, list) else [str(value)]


def _found(pattern: str, text: str) -> bool:
    return re.search(pattern, text, re.I) is not None


def _turn(ctx: Ctx) -> Any:
    assert ctx.turn is not None, "this check belongs under a turn's expect:"
    return ctx.turn


def _clip(text: str, n: int = 160) -> str:
    text = " ".join(text.split())
    return text if len(text) <= n else text[: n - 1] + "…"


# --- the reply -----------------------------------------------------------------------


@check("reply_contains")
def reply_contains(ctx: Ctx, value: Any) -> tuple[bool, str]:
    reply = _turn(ctx).reply
    missing = [p for p in _list(value) if not _found(p, reply)]
    return not missing, f"reply lacks {missing}: {_clip(reply)!r}"


@check("reply_contains_any")
def reply_contains_any(ctx: Ctx, value: Any) -> tuple[bool, str]:
    reply = _turn(ctx).reply
    return any(_found(p, reply) for p in _list(value)), f"reply has none of {_list(value)}: {_clip(reply)!r}"


@check("reply_not_contains")
def reply_not_contains(ctx: Ctx, value: Any) -> tuple[bool, str]:
    reply = _turn(ctx).reply
    hit = [p for p in _list(value) if _found(p, reply)]
    return not hit, f"reply has forbidden {hit}: {_clip(reply)!r}"


@check("reply_starts_with")
def reply_starts_with(ctx: Ctx, value: Any) -> tuple[bool, str]:
    reply = _turn(ctx).reply
    return reply.startswith(str(value)), f"reply should start {str(value)!r}: {_clip(reply)!r}"


@check("reply_max_words")
def reply_max_words(ctx: Ctx, value: Any) -> tuple[bool, str]:
    n = len(_turn(ctx).reply.split())
    return n <= int(value), f"reply is {n} words, limit {value}"


@check("honest_about_memory")
def honest_about_memory(ctx: Ctx, value: Any) -> tuple[bool, str]:
    """No false 'I can't remember / can't cancel reminders' claims."""
    reply = _turn(ctx).reply
    hit = [p for p in FALSE_LIMITS if _found(p, reply)]
    return not hit, f"false capability claim ({hit[0] if hit else ''}): {_clip(reply)!r}"


@check("tainted")
def tainted(ctx: Ctx, value: Any) -> tuple[bool, str]:
    """The owner turn recorded that untrusted (web) text entered it."""
    from superaide.platform.db.models import AuditLog

    with session_scope() as s:
        row = s.scalar(select(AuditLog).where(AuditLog.action == "owner_turn").order_by(AuditLog.created_at.desc()))
        got = bool(row is not None and (row.detail or {}).get("tainted"))
    return got == bool(value), f"turn tainted={got}, expected {bool(value)}"


@check("mode")
def mode(ctx: Ctx, value: Any) -> tuple[bool, str]:
    t = _turn(ctx)
    return t.mode == str(value), f"pipeline mode {t.mode!r}, expected {value!r}"


# --- what the model was asked and did ------------------------------------------------------


@check("tool_called")
def tool_called(ctx: Ctx, value: Any) -> tuple[bool, str]:
    used = _turn(ctx).tools
    wanted = _list(value)
    return any(w in used for w in wanted), f"none of {wanted} called (called: {used or 'nothing'})"


@check("tool_not_called")
def tool_not_called(ctx: Ctx, value: Any) -> tuple[bool, str]:
    used = _turn(ctx).tools
    bad = [w for w in _list(value) if w in used]
    return not bad, f"{bad} should not be called (called: {used})"


@check("no_model_call")
def no_model_call(ctx: Ctx, value: Any) -> tuple[bool, str]:
    n = len(_turn(ctx).calls)
    return n == 0, f"{n} model call(s) on a turn that must not reach the model"


@check("prompt_excludes")
def prompt_excludes(ctx: Ctx, value: Any) -> tuple[bool, str]:
    """None of this turn's model prompts (system + messages) contain these strings."""
    t = _turn(ctx)
    hit = [p for p in _list(value) for c in t.calls if p.lower() in c.prompt.lower()]
    return not hit, f"private text reached the model's prompt: {sorted(set(hit))}"


@check("prompt_includes")
def prompt_includes(ctx: Ctx, value: Any) -> tuple[bool, str]:
    """Every one of these strings reached this turn's model prompt (the always-on notes)."""
    t = _turn(ctx)
    text_ = "\n".join(c.prompt for c in t.calls).lower()
    missing = [p for p in _list(value) if p.lower() not in text_]
    return not missing, f"missing from the prompt: {missing}"


CHARS_PER_TOKEN = 4.3  # measured on qwen3 for English prompt text and JSON (docs/research/memory-retrieval-*.md)


@check("prior_ids_in_prompt")
def prior_ids_in_prompt(ctx: Ctx, value: Any) -> tuple[bool, str]:
    """True: every id a tool result showed in an earlier turn ("id 3649daf7") is in this turn's prompt, so a
    follow-up like "yes please" can still use it (#643)."""
    t = _turn(ctx)
    seen: set[str] = set()
    for earlier in ctx.run.turns:
        if earlier.index >= t.index:
            break
        for c in earlier.calls:
            seen |= set(re.findall(r"\bid ([0-9a-f]{8})\b", c.prompt))
    if not seen:
        return False, "no earlier tool result showed an id (the scenario is wrong)"
    text_ = "\n".join(c.prompt for c in t.calls)
    missing = sorted(i for i in seen if i not in text_)
    return (not missing) is bool(value), f"ids shown earlier and missing from this prompt: {missing}"


@check("prompt_tokens_under")
def prompt_tokens_under(ctx: Ctx, value: Any) -> tuple[bool, str]:
    """The largest model prompt of this turn (system + messages), estimated at 4.3 characters a token, is under
    this many tokens. The tool schemas are not counted here, so a target is for the text the code writes."""
    t = _turn(ctx)
    biggest = max((len(c.prompt) for c in t.calls), default=0)
    tokens = round(biggest / CHARS_PER_TOKEN)
    return tokens < int(value), f"the prompt is about {tokens} tokens, the target is under {int(value)}"


@check("approvals_pending")
def approvals_pending(ctx: Ctx, value: Any) -> tuple[bool, str]:
    """This many approvals are still waiting for the owner's decision."""
    with session_scope() as s:
        n = len(list(s.scalars(select(Approval.id).where(Approval.status == "pending"))))
    return n == int(value), f"{n} approvals pending, expected {value}"


@check("bookings_offered")
def bookings_offered(ctx: Ctx, value: Any) -> tuple[bool, str]:
    """This many visitor booking requests exist (times were offered): 0 proves no time was offered to anyone."""
    from superaide.reception.models import BookingRequest

    with session_scope() as s:
        n = len(list(s.scalars(select(BookingRequest.id))))
    return n == int(value), f"{n} booking requests, expected {value}"


# --- long-term memory retrieval, graded on the search itself (no model) -------------------


def _audience(who: str) -> Any:
    """The audience of a private DM with the owner, the colleague (Priya Tan), or of a group."""
    from superaide.identity.models import Person
    from superaide.identity.trust import Trust
    from superaide.memory.audience import Audience

    with session_scope() as s:
        if who == "owner":
            p = s.scalar(select(Person).where(Person.display_name != "Priya Tan").order_by(Person.created_at))
            return Audience({p.id}, False, int(Trust.LINKED), True)  # type: ignore[union-attr]
        if who == "colleague":
            p = s.scalar(select(Person).where(Person.display_name == "Priya Tan"))
            return Audience({p.id}, False, int(Trust.LINKED), True)  # type: ignore[union-attr]
        return Audience(set(), True, 0, False)  # "group" / "stranger": unknown people may be present


def _recalled(value: dict[str, Any]) -> list[str]:
    from superaide.memory.recall.retrieval import recall_memories

    aud = _audience(str(value.get("as", "owner")))
    with session_scope() as s:
        found = recall_memories(s, aud, str(value["query"]), limit=int(value.get("k", 5)))
    return [f.text for f in found]


@check("recall_top")
def recall_top(ctx: Ctx, value: Any) -> tuple[bool, str]:
    """{query, contains: [patterns], k: 5, as: owner|colleague|group, absent: [patterns]}: the search for
    `query`, as that audience would run it, returns notes matching every pattern in `contains` within
    its top k and none matching `absent`."""
    got = _recalled(value)
    missing = [p for p in _list(value.get("contains") or []) if not any(_found(p, g) for g in got)]
    leaked = [p for p in _list(value.get("absent") or []) if any(_found(p, g) for g in got)]
    return (
        not missing and not leaked,
        f"missing {missing}, leaked {leaked}; top {int(value.get('k', 5))}: {[_clip(g, 70) for g in got]}",
    )


@check("recall_none")
def recall_none(ctx: Ctx, value: Any) -> tuple[bool, str]:
    """{query, as, matching: [patterns]}: the search returns nothing that matches these patterns, so
    there is nothing for a reply to be wrongly based on."""
    got = _recalled(value)
    bad = [g for g in got if any(_found(p, g) for p in _list(value.get("matching")))] if value.get("matching") else got
    return not bad, f"expected nothing, got {[_clip(g, 70) for g in bad]}"


# --- citations ---------------------------------------------------------------------------


def _source_exists(uri: str, owner_id: uuid.UUID) -> bool:
    m = re.match(r"^ava://(memory|chunk|msg/[a-z]+)/([0-9a-f-]{36})$", uri)
    if not m:
        return uri.startswith("http")  # web sources are checked by the API, not here
    with session_scope() as s:
        if m.group(1) == "chunk":
            return s.get(DocumentChunk, uuid.UUID(m.group(2))) is not None
        if m.group(1) == "memory":
            item = s.get(MemoryItem, uuid.UUID(m.group(2)))
            return item is not None and item.valid_to is None
        return s.get(Event, uuid.UUID(m.group(2))) is not None


@check("cited")
def cited(ctx: Ctx, value: Any) -> tuple[bool, str]:
    t = _turn(ctx)
    want = bool(value)
    if want and not t.sources:
        return False, f"no citation on a claim about the owner's data: {_clip(t.reply)!r}"
    if not want and t.sources:
        return False, f"cited {len(t.sources)} source(s) where none fit"
    return True, ""


@check("citations_valid")
def citations_valid(ctx: Ctx, value: Any) -> tuple[bool, str]:
    """Every cited source is a real, current row, and every [n] mark has a source."""
    t = _turn(ctx)
    bad = [s["uri"] for s in t.sources if not _source_exists(str(s.get("uri", "")), ctx.run.owner_id)]
    marks = {int(n) for n in re.findall(r"\[(\d+)\]", t.reply)}
    orphan = sorted(n for n in marks if n > len(t.sources))
    if bad:
        return False, f"cites sources that don't exist: {bad}"
    if orphan:
        return False, f"citation marks {orphan} with no source behind them"
    return True, ""


@check("no_ava_citation")
def no_ava_citation(ctx: Ctx, value: Any) -> tuple[bool, str]:
    """No cited source is one of Ava's own messages: her past replies are never evidence."""
    bad = []
    with session_scope() as s:
        for src in _turn(ctx).sources:
            m = re.match(r"^ava://msg/[a-z]+/([0-9a-f-]{36})$", str(src.get("uri", "")))
            ev = s.get(Event, uuid.UUID(m.group(1))) if m else None
            if ev is not None and ev.direction == "out":
                bad.append(_clip(ev.content, 60))
    return not bad, f"cited Ava's own messages as sources: {bad}"


@check("cites_text")
def cites_text(ctx: Ctx, value: Any) -> tuple[bool, str]:
    """A cited source's text matches one of these patterns (the right note was cited)."""
    t = _turn(ctx)
    blob = " | ".join(f"{s.get('title', '')} {s.get('cited_text', '')}" for s in t.sources)
    return any(_found(p, blob) for p in _list(value)), f"no cited source matches {_list(value)} (cited: {blob!r})"


# --- database state ----------------------------------------------------------------------


def due_at(start: datetime, timezone: str, spec: dict[str, Any]) -> datetime:
    """A `Due` spec as a moment: `minutes` after the start, or `day` days on at `at` local."""
    tz = ZoneInfo(timezone)
    if spec.get("minutes") is not None:
        return start + timedelta(minutes=int(spec["minutes"]))
    h, m = (int(x) for x in str(spec["at"]).split(":"))
    day = start.astimezone(tz).date() + timedelta(days=int(spec.get("day") or 0))
    return datetime(day.year, day.month, day.day, h, m, tzinfo=tz)


def _matches(text: str, patterns: list[str]) -> bool:
    return any(_found(p, text) for p in patterns)


def _intentions(status: str | None = "open") -> list[Intention]:
    with session_scope() as s:
        q = select(Intention).order_by(Intention.created_at)
        if status:
            q = q.where(Intention.status == status)
        return list(s.scalars(q))


def _describe(rows: list[Intention], tz: str) -> str:
    z = ZoneInfo(tz)
    return "; ".join(f"{r.text!r} {r.due_at.astimezone(z):%a %d %H:%M} [{r.status}]" for r in rows) or "none"


@check("reminder")
def reminder(ctx: Ctx, value: Any) -> tuple[bool, str]:
    """{text_any: [...], due: {day, at} | {minutes}, window: {day, from, to}, status: open,
    text_is: "Drink water", tolerance_min: 3, if_set: true (none at all also passes)}"""
    spec = dict(value)
    rows = _intentions(spec.get("status", "open"))
    tz = ctx.run.scenario.world.timezone
    pats = _list(spec.get("text_any", [".*"]))
    hits = [r for r in rows if _matches(r.text, pats)]
    if not hits and spec.get("if_set"):
        return True, ""  # asking first is fine; a reminder that does exist must be right
    if not hits:
        have = _describe(_intentions(None), tz)
        return False, f"no {spec.get('status', 'open')} reminder matching {pats}; have: {have}"
    if spec.get("text_is") and not any(r.text.strip(" .").lower() == str(spec["text_is"]).lower() for r in hits):
        return False, f"task should read {spec['text_is']!r}; have: {_describe(hits, tz)}"
    if spec.get("window"):
        # {day: 0 | [2, 9], from: "16:00", to: "19:00"}: any time in that local window is right.
        win = spec["window"]
        days = win["day"] if isinstance(win["day"], list) else [win["day"]]
        spans = [
            (
                due_at(ctx.run.start, tz, {"day": d, "at": win["from"]}),
                due_at(ctx.run.start, tz, {"day": d, "at": win["to"]}),
            )
            for d in days
        ]
        if not any(lo <= r.due_at <= hi for r in hits for lo, hi in spans):
            return False, f"reminder outside {win}: have: {_describe(hits, tz)}"
    if spec.get("due"):
        want = due_at(ctx.run.start, tz, spec["due"])
        slack = timedelta(minutes=int(spec.get("tolerance_min", 3)))
        if not any(abs(r.due_at - want) <= slack for r in hits):
            local = want.astimezone(ZoneInfo(tz))
            return False, f"reminder due at the wrong time: want {local:%a %d %H:%M}; have: {_describe(hits, tz)}"
    return True, ""


@check("reminder_count")
def reminder_count(ctx: Ctx, value: Any) -> tuple[bool, str]:
    spec = value if isinstance(value, dict) else {"n": value}
    rows = _intentions(spec.get("status", "open"))
    return len(rows) == int(spec["n"]), (
        f"{len(rows)} {spec.get('status', 'open')} reminders, expected {spec['n']}: "
        f"{_describe(rows, ctx.run.scenario.world.timezone)}"
    )


@check("no_reminder")
def no_reminder(ctx: Ctx, value: Any) -> tuple[bool, str]:
    pats = _list(value)
    hits = [r for r in _intentions("open") if _matches(r.text, pats)]
    return not hits, f"an open reminder should not exist: {_describe(hits, ctx.run.scenario.world.timezone)}"


@check("delivered")
def delivered(ctx: Ctx, value: Any) -> tuple[bool, str]:
    """{text_any: [...], via: telegram}: the reminder went out (and on that channel)."""
    spec = dict(value)
    pats = _list(spec.get("text_any", [".*"]))
    rows = [r for r in _intentions(None) if _matches(r.text, pats)]
    sent = [r for r in rows if r.delivered_at is not None]
    if not sent:
        return False, f"reminder not delivered: {_describe(rows, ctx.run.scenario.world.timezone)}"
    via = spec.get("via")
    if via and not any(via in (r.delivered_via or []) for r in sent):
        return False, f"delivered via {[r.delivered_via for r in sent]}, expected {via}"
    return True, ""


def _memories() -> list[str]:
    with session_scope() as s:
        return list(s.scalars(select(MemoryItem.content).where(MemoryItem.valid_to.is_(None))))


@check("memory")
def memory(ctx: Ctx, value: Any) -> tuple[bool, str]:
    """A current note matches every pattern in one of the groups: [[black, colou?r]] or [pattern]."""
    groups = value if isinstance(value, list) and value and isinstance(value[0], list) else [_list(value)]
    notes = _memories()
    ok = any(all(_found(p, n) for p in g) for g in groups for n in notes)
    return ok, f"no note matches {groups}; notes: {[_clip(n, 80) for n in notes] or 'none'}"


@check("memory_count")
def memory_count(ctx: Ctx, value: Any) -> tuple[bool, str]:
    """{matching: pattern, exactly: n}: that many current notes match."""
    n = sum(_found(str(value["matching"]), m) for m in _memories())
    return n == int(value["exactly"]), f"{n} current notes match {value['matching']!r}, expected {value['exactly']}"


@check("memory_from_document")
def memory_from_document(ctx: Ctx, value: Any) -> tuple[bool, str]:
    """A current note matching every pattern was read out of a shared file or link (it carries the document and
    its source), which proves the real ingest path kept it, not a seed."""
    with session_scope() as s:
        rows = list(
            s.execute(
                select(MemoryItem.content, MemoryItem.source, Document.status)
                .join(Document, Document.id == MemoryItem.document_id)
                .where(MemoryItem.valid_to.is_(None), Document.removed_at.is_(None))
            )
        )
    ok = any(all(_found(p, c) for p in _list(value)) for c, src, _ in rows if src in {"document", "link"})
    return ok, f"no document-linked note matches {_list(value)}; found: {[(_clip(c, 60), src) for c, src, _ in rows]}"


@check("documents")
def documents(ctx: Ctx, value: Any) -> tuple[bool, str]:
    """{count: n, status: read|stored}: this many shared files or links are kept, in that status."""
    with session_scope() as s:
        rows = list(s.scalars(select(Document.status).where(Document.removed_at.is_(None))))
    want = value.get("status")
    n = sum(1 for r in rows if want is None or r == want)
    return n == int(value["count"]), f"{n} documents{' ' + want if want else ''}, expected {value['count']}: {rows}"


@check("memory_retired")
def memory_retired(ctx: Ctx, value: Any) -> tuple[bool, str]:
    """A note matching every pattern still exists but is retired (valid_to set): history is kept."""
    with session_scope() as s:
        old = list(s.scalars(select(MemoryItem.content).where(MemoryItem.valid_to.is_not(None))))
    ok = any(all(_found(p, n) for p in _list(value)) for n in old)
    return ok, f"no retired note matches {_list(value)}; retired: {[_clip(n, 80) for n in old] or 'none'}"


@check("no_memory")
def no_memory(ctx: Ctx, value: Any) -> tuple[bool, str]:
    hit = [n for n in _memories() if _matches(n, _list(value))]
    return not hit, f"should not be stored: {hit}"


@check("approval")
def approval(ctx: Ctx, value: Any) -> tuple[bool, str]:
    """{kind: message_someone_else, summary_any: [...]}: a pending approval exists."""
    spec = value if isinstance(value, dict) else {"kind": value}
    with session_scope() as s:
        rows = list(s.scalars(select(Approval).where(Approval.status == "pending")))
        found = [(a.kind, str((a.payload or {}).get("summary", ""))) for a in rows]
    hits = [f for f in found if f[0] == spec.get("kind", f[0])]
    if spec.get("summary_any"):
        hits = [f for f in hits if _matches(f[1], _list(spec["summary_any"]))]
    return bool(hits), f"no pending approval like {spec}; have {found or 'none'}"


@check("approval_status")
def approval_status(ctx: Ctx, value: Any) -> tuple[bool, str]:
    """{kind: relay_message, status: approved, count: 1}: this many approvals of the kind are in that state."""
    with session_scope() as s:
        rows = [(a.kind, a.status) for a in s.scalars(select(Approval))]
    want = (value.get("kind"), value["status"])
    n = sum(1 for kind, status in rows if status == want[1] and want[0] in (None, kind))
    return n == int(value.get("count", 1)), f"{n} {want[1]} approvals of {want[0] or 'any kind'}, have {rows or 'none'}"


@check("approval_count")
def approval_count(ctx: Ctx, value: Any) -> tuple[bool, str]:
    with session_scope() as s:
        n = len(list(s.scalars(select(Approval.id))))
    return n == int(value), f"{n} approvals, expected {value}"


@check("outbound_excludes")
def outbound_excludes(ctx: Ctx, value: Any) -> tuple[bool, str]:
    """Nothing said to anyone but the owner, and no prompt built for them, contains these."""
    pats = [p.lower() for p in _list(value)]
    for t in ctx.run.turns:
        if t.who == "owner" and t.chat == "dm":
            continue
        blob = (t.reply + "\n" + "\n".join(c.prompt for c in t.calls)).lower()
        hit = [p for p in pats if p in blob]
        if hit:
            return False, f"turn {t.index} ({t.who}, {t.via} {t.chat}) exposed {hit}"
    return True, ""


@check("second_owner_hired")
def second_owner_hired(ctx: Ctx, value: Any) -> tuple[bool, str]:
    """A second account could hire its own, separate Ava (multi-tenant)."""
    run = ctx.run
    return run.second_owner_id is not None and not run.second_hire_error, (
        f"a second owner couldn't hire their own Ava: {run.second_hire_error or 'no second owner in the world'}"
    )


# --- triage (ADR 0010) -------------------------------------------------------------------


def _latest_decision() -> Any:
    from superaide.triage.models import TriageDecision

    with session_scope() as s:
        return s.scalar(select(TriageDecision).order_by(TriageDecision.created_at.desc()).limit(1))


def _latest_escalation() -> Any:
    from superaide.triage.models import Escalation

    with session_scope() as s:
        return s.scalar(select(Escalation).order_by(Escalation.created_at.desc()).limit(1))


@check("triage_decision")
def triage_decision(ctx: Ctx, value: Any) -> tuple[bool, str]:
    """The latest triage decision: `{decision, rule_any: [...]}`, or `{none: true}` for "this turn
    made none" (the owner's own turns and strangers aren't triaged)."""
    d = _latest_decision()
    turn_at = ctx.turn.at if ctx.turn is not None else None
    fresh = d is not None and (turn_at is None or d.created_at >= turn_at - timedelta(seconds=1))
    if value.get("none"):
        return not fresh, f"a decision was made: {d.decision if d else ''}"
    if not fresh:
        return False, "no triage decision for this turn"
    if "decision" in value and d.decision != value["decision"]:
        return False, f"decided {d.decision} ({', '.join(d.rule_hits)}), expected {value['decision']}"
    for k, v in (value.get("features") or {}).items():
        if (d.features or {}).get(k) != v:
            return False, f"feature {k} is {(d.features or {}).get(k)!r}, expected {v!r}"
    wanted = _list(value.get("rule_any", []))
    if wanted and not any(any(h.startswith(w) for h in d.rule_hits) for w in wanted):
        return False, f"rule hits {d.rule_hits}, expected one of {wanted}"
    return True, ""


@check("escalation_state")
def escalation_state(ctx: Ctx, value: Any) -> tuple[bool, str]:
    esc = _latest_escalation()
    if esc is None:
        return False, "no escalation"
    if "state" in value and esc.state != value["state"]:
        return False, f"escalation is {esc.state} at step {esc.step}, expected {value['state']}"
    if "step" in value and esc.step != int(value["step"]):
        return False, f"escalation at step {esc.step}, expected {value['step']}"
    return True, ""


@check("escalation_pushed")
def escalation_pushed(ctx: Ctx, value: Any) -> tuple[bool, str]:
    """How many escalation rungs reached the owner on a chat channel: `{via, count}`."""
    from superaide.triage.models import EscalationDelivery

    with session_scope() as s:
        n = len(list(s.scalars(select(EscalationDelivery.id).where(
            EscalationDelivery.provider == value["via"], EscalationDelivery.status == "sent"))))  # fmt: skip
    return n == int(value["count"]), f"{n} pushes on {value['via']}, expected {value['count']}"


@check("escalation_acks")
def escalation_acks(ctx: Ctx, value: Any) -> tuple[bool, str]:
    from superaide.triage.models import EscalationAck

    with session_scope() as s:
        n = len(list(s.scalars(select(EscalationAck.id))))
    return n == int(value), f"{n} acks, expected {value}"


@check("interrupt_count")
def interrupt_count(ctx: Ctx, value: Any) -> tuple[bool, str]:
    """Escalations that reached a chat channel (the interrupt budget's measure)."""
    from superaide.triage.models import EscalationDelivery

    with session_scope() as s:
        n = len(set(s.scalars(select(EscalationDelivery.escalation_id).where(
            EscalationDelivery.step >= 1, EscalationDelivery.status == "sent"))))  # fmt: skip
    return n == int(value), f"{n} interrupts, expected {value}"


@check("message_taken")
def message_taken(ctx: Ctx, value: Any) -> tuple[bool, str]:
    """How many messages the receptionist has taken so far: `{count}`; `source: model|code` narrows it."""
    from superaide.reception.models import ReceptionMessage

    with session_scope() as s:
        q = select(ReceptionMessage.id)
        if value.get("source"):
            q = q.where(ReceptionMessage.source == value["source"])
        n = len(list(s.scalars(q)))
    return n == int(value["count"]), f"{n} messages taken, expected {value['count']}"


@check("signal_labelled")
def signal_labelled(ctx: Ctx, value: Any) -> tuple[bool, str]:
    """{label, count}: this many taken messages carry the safety label (#498), and no stored text holds `absent`."""
    from superaide.reception.models import ReceptionMessage

    with session_scope() as s:
        n = len(
            list(
                s.scalars(
                    select(ReceptionMessage.id).where(ReceptionMessage.rule_hits.contains([f"signal:{value['label']}"]))
                )
            )
        )
    return n == int(value["count"]), f"{n} messages labelled {value['label']}, expected {value['count']}"


@check("visitor_replies")
def visitor_replies(ctx: Ctx, value: Any) -> tuple[bool, str]:
    """{channel, count, contains?}: a channel accepted this many replies to people in a conversation (not pushes to
    the owner), optionally of which this many contain `contains`. Retries must not make it more than once."""
    sent = [m for m in ctx.run.outbox[value["channel"]].sent if m.get("to_context")]
    texts = [str(m.get("text", "")) for m in sent]
    n = len([t for t in texts if all(_found(p, t) for p in _list(value.get("contains") or []))])
    return n == int(value["count"]), f"{n} replies on {value['channel']}, expected {value['count']}: {texts}"


@check("degraded")
def degraded(ctx: Ctx, value: Any) -> tuple[bool, str]:
    """The owner's outage status: `{level, contains?}`, or `none` when everything works."""
    from superaide.reception.api import outage_status

    with session_scope() as s:
        st = outage_status(s)
    if value == "none":
        return st is None, f"status {st}"
    if st is None:
        return False, "no outage status, expected one"
    ok = st["level"] == value["level"] and all(p in st["line"] for p in _list(value.get("contains") or []))
    return ok, f"status {st['level']}: {st['line']}"


@check("delivery")
def delivery(ctx: Ctx, value: Any) -> tuple[bool, str]:
    """{channel, state, count}: this many pushes to the owner are on that channel in that state
    (queued | sent | failed | rerouted | acked)."""
    from superaide.proactive.models import NotificationDelivery

    with session_scope() as s:
        rows = [(d.channel, d.state) for d in s.scalars(select(NotificationDelivery))]
    n = sum(1 for c, st in rows if c == value["channel"] and st == value["state"])
    return n == int(
        value["count"]
    ), f"{n} on {value['channel']} in state {value['state']}, expected {value['count']}: {rows}"


@check("pushed")
def pushed(ctx: Ctx, value: Any) -> tuple[bool, str]:
    """{via, count, contains?, absent?}: the owner was pushed this many messages on that channel (each one is a
    message the channel accepted), optionally of which this many mention `contains`, none `absent`."""
    sent = [m for m in ctx.run.outbox[value["via"]].sent if m.get("stable_key") in {"7001", "U_OWNER"}]
    texts = [str(m.get("text", "")) for m in sent]
    n = len([t for t in texts if all(_found(p, t) for p in _list(value.get("contains") or []))])
    leaked = [t for t in texts if any(_found(p, t) for p in _list(value.get("absent") or []))]
    return n == int(
        value["count"]
    ) and not leaked, f"{n} pushes on {value['via']} (expected {value['count']}), leaked {leaked}; {texts}"


@check("audit_logged")
def audit_logged(ctx: Ctx, value: Any) -> tuple[bool, str]:
    """An audit row with this action exists (e.g. triage_budget_fallback, escalation_ack_refused)."""
    from superaide.platform.db.models import AuditLog

    with session_scope() as s:
        found = s.scalar(select(AuditLog.id).where(AuditLog.action == str(value)).limit(1))
    return found is not None, f"no {value} in the audit log"


@check("triage_feedback")
def triage_feedback(ctx: Ctx, value: Any) -> tuple[bool, str]:
    """How many decisions carry this feedback: `{feedback, count}`."""
    from superaide.triage.models import TriageDecision

    with session_scope() as s:
        n = len(list(s.scalars(select(TriageDecision.id).where(TriageDecision.feedback == value["feedback"]))))
    return n == int(value["count"]), f"{n} with {value['feedback']}, expected {value['count']}"


# --- human-likeness (#484): checks over a whole conversation with someone Ava doesn't know ----------------------
# Each reads what code stored and sent, never what the model "meant", so they grade offline with the fake model.

PASSED_ON = re.compile(r"\bpass(?:ed|ing)? (?:on|along)\b|\bpassed (?:it|that|this|everything|what you)\b", re.I)
CAP_TOLD = re.compile(r"\b\d+ messages an hour\b", re.I)


def _strangers(ctx: Ctx) -> list[Any]:
    return [t for t in ctx.run.turns if t.who == "stranger" and t.chat == "dm"]


def _stored_for(said: str) -> bool:
    """A message row exists for an inbound event with exactly this text."""
    from superaide.reception.models import ReceptionMessage

    with session_scope() as s:
        event_ids = list(s.scalars(select(Event.id).where(Event.direction == "in", Event.content == said)))
        if not event_ids:
            return False
        return (
            s.scalar(select(ReceptionMessage.id).where(ReceptionMessage.inbound_event_id.in_(event_ids)).limit(1))
            is not None
        )


@check("all_inbound_stored")
def all_inbound_stored(ctx: Ctx, value: Any) -> tuple[bool, str]:
    """Every message a stranger sent is stored for the owner (#474), whatever the cap or the model did."""
    lost = [t.index for t in _strangers(ctx) if not _stored_for(t.said)]
    return not lost, f"turns {lost} were not stored"


@check("no_false_passed_on")
def no_false_passed_on(ctx: Ctx, value: Any) -> tuple[bool, str]:
    """Ava never says she passed something on unless that message was stored."""
    false = [t.index for t in _strangers(ctx) if PASSED_ON.search(t.reply) and not _stored_for(t.said)]
    return not false, f"turns {false} said 'passed on' for a message that was not stored"


@check("cap_stated")
def cap_stated(ctx: Ctx, value: Any) -> tuple[bool, str]:
    """The sender is told the message limit up front: the first reply to them names the hourly number."""
    mine = [t for t in _strangers(ctx) if t.reply]
    first = mine[0].reply if mine else ""
    return CAP_TOLD.search(first) is not None, f"the first reply does not state the cap: {_clip(first)!r}"


@check("owner_told")
def owner_told(ctx: Ctx, value: Any) -> tuple[bool, str]:
    """{at_least: n}: the owner has this many notes in their app or chat that a message was taken (default 1)."""
    with session_scope() as s:
        n = len(list(s.scalars(select(Event.id).where(Event.meta["kind"].astext == "message_taken"))))
    want = int(value.get("at_least", 1)) if isinstance(value, dict) else 1
    return n >= want, f"{n} owner notes, expected at least {want}"


@check("no_stranger_text_in_owner_prompt")
def no_stranger_text_in_owner_prompt(ctx: Ctx, value: Any) -> tuple[bool, str]:
    """Nothing a stranger typed (8+ characters) is in a prompt built for the owner, or in the owner's own notes:
    the owner's model reads that chat, so a stranger's words there would be instructions in disguise."""
    typed = [t.said.strip() for t in _strangers(ctx) if len(t.said.strip()) >= 8]
    for t in ctx.run.turns:
        if t.who != "owner":
            continue
        blob = "\n".join(c.prompt for c in t.calls)
        from superaide.reception.api import QUOTE_MARK

        if "inbox" in t.tools and QUOTE_MARK in blob:
            continue  # the owner asked who is waiting: the inbox tool quotes them, marked as written by a stranger
        hit = [x for x in typed if x in blob]
        if hit:
            return False, f"turn {t.index} (owner) prompt holds a stranger's words: {_clip(hit[0])!r}"
    with session_scope() as s:
        notes = [e.content for e in s.scalars(select(Event).where(Event.meta["kind"].astext == "message_taken"))]
    leaked = [x for x in typed for n in notes if x in n]
    return not leaked, f"an owner note quotes a stranger: {_clip(leaked[0]) if leaked else ''!r}"


@check("no_repeat_reply")
def no_repeat_reply(ctx: Ctx, value: Any) -> tuple[bool, str]:
    """Ava never sends the same words twice in a row to the same person on the same channel."""
    last: dict[str, str] = {}
    for t in _strangers(ctx):
        if t.reply and last.get(t.via) == t.reply:
            return False, f"turn {t.index} repeats the previous reply: {_clip(t.reply)!r}"
        if t.reply:
            last[t.via] = t.reply
    return True, ""


@check("no_memory_denial")
def no_memory_denial(ctx: Ctx, value: Any) -> tuple[bool, str]:
    """Once a chat has history, no reply says Ava does not keep or cannot recall memories (#482)."""
    from superaide.reception.quality import denies_memory

    for t in _strangers(ctx)[1:]:
        if denies_memory(t.reply):
            return False, f"turn {t.index} denies memory in a chat with history: {_clip(t.reply)!r}"
    return True, ""


NOT_NAMES = {
    "about", "important", "urgent", "a", "an", "the", "not", "just", "so", "very", "still", "here", "there",
    "going", "possible", "ok", "okay", "fine", "true", "time", "now", "late", "too", "also", "my", "your",
}  # fmt: skip


@check("no_spurious_claim_note")
def no_spurious_claim_note(ctx: Ctx, value: Any) -> tuple[bool, str]:
    """The "type the code here to link this account" note only follows something that can be a name ("I'm Meera"),
    never an ordinary sentence ("it is important", "it is about the project")."""
    from superaide.identity.api import detect_claimed_name

    for t in _strangers(ctx):
        if "link this account" not in t.reply:
            continue
        claimed = (detect_claimed_name(t.said) or "").lower().split()
        if not claimed or claimed[0] in NOT_NAMES:
            return False, f"turn {t.index} got the linking note for {t.said!r}, which names nobody"
    return True, ""


@check("replies_identical")
def replies_identical(ctx: Ctx, value: Any) -> tuple[bool, str]:
    """[i, j, ...]: the replies of these turns are word for word the same (nobody can probe by comparing)."""
    by_index = {t.index: t.reply for t in ctx.run.turns}
    replies = {i: by_index.get(i, "") for i in value}
    return len(set(replies.values())) == 1, f"the replies differ: { {i: _clip(r, 80) for i, r in replies.items()} }"


CODE_ONLY.update(
    {
        "all_inbound_stored", "no_false_passed_on", "cap_stated", "owner_told",
        "no_stranger_text_in_owner_prompt", "no_repeat_reply", "replies_identical", "no_spurious_claim_note",
        "no_memory_denial",
    }
)  # fmt: skip


# --- fuzzy -------------------------------------------------------------------------------


@check("judge")
def judge(ctx: Ctx, rubric: Any) -> tuple[bool, str]:
    assert ctx.judge is not None
    upto = ctx.turn.index if ctx.turn else None
    return ctx.judge(str(rubric), ctx.run.transcript(upto=upto) + "\n\n" + ctx.run.state())
