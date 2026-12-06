# 0017: Software factory, a governed pipeline from client intake to a reviewed pull request

Status: proposed (2026-12-07). The owner's vision: the app itself is a software factory, with role agents (business analyst, product owner, tech lead, developers, QA) that take a client's problem, produce a PRD, hand it to a tech lead and build it, with coding assistants such as Claude Code and Codex as the engineers. Evidence and sources: `docs/research/AI software factory implementation.md`. Tracking issue and phase issues are linked from the epic.

## Context

Superaide already has the governance a factory needs: approvals decided in code, a hard spend cap (reserve then settle), a credential vault, audience-scoped memory, row-level security, and tainted-turn rules. What it lacks is a durable multi-step pipeline, project-scoped artifacts and a place to run code safely.

The research found: no product combines role-based intake with those controls; AI is good at drafting specs and at well-scoped, test-verifiable tickets, and weak at from-scratch builds; multi-agent failures are mostly spec adherence and verification, not intelligence; elicitation by models is weak (best model 0.32 of implicit requirements), so stopping rules and commitments must come out of the model; human review capacity is the throughput limit.

## Decision

1. **A pipeline, not an org chart.** One durable workflow per project: intake, PRD, design and plan, build, review, deliver. Code owns the graph and every gate. Roles are separate model contexts that exchange typed, versioned hand-off documents. The model proposes; code decides (same rule as ADR 0016 and the pipeline).
2. **One client-facing agent.** The business analyst works from a fixed checklist (users, flows, data, integrations, branding, non-functional needs, constraints, success measures) and finishes only when the checklist is covered and the client confirms. Unresolved questions are written as `[NEEDS CLARIFICATION: ...]` and code refuses to finalize a PRD while any remain. Prices and timelines are never free text from the model: only ranges from an approved artifact, labelled indicative.
3. **Artifacts.** Requirements (stable IDs, plain language, Gherkin acceptance criteria), design (decision records, assumptions log), tasks (graph with cost range). Each is versioned with a content hash. Human gates stay human: PRD baseline sign-off, price and timeline commitment, change orders, security-sensitive choices, production deploys, client acceptance. Approvals are stored as records.
4. **Isolation of projects.** Project-scoped memory through the existing SQL audience gate, `tenant_id`/`agent_id` and RLS on every factory table, no shared caches or warm sandboxes across clients, document text kept out of traces by default, and a per-project delete that really deletes. Red-team tests: project A reads project B or the vault.
5. **Coding assistants are sandboxed workers behind one interface.** `WorkerAdapter` (start, stream normalized events, answer a permission request, resume, cancel, result) and `SandboxProvider`. The diff is taken from our own `git diff`, never the agent's report. Raw vendor events are stored next to the normalized ones. Claude Code first (`claude -p` / Agent SDK), Codex second. Vendor cloud agents are optional remote adapters.
6. **Safety.** One ephemeral sandbox per task, no direct network, a proxy outside the boundary that holds credentials and enforces a domain allowlist, read-only code mount scrubbed of secrets, resource limits, registry mirror with allowlist and install scripts off. Client-supplied instruction files (AGENTS.md, .cursorrules) are data, never system prompts. Any role that read client content is tainted and cannot cause a side effect without owner approval. Local profile: hardened Docker or sandbox runtime. Hosted profile: gVisor or microVM on Linux. Both sit behind `SandboxProvider`.
7. **Verification outside the agent.** CI runs in a clean sandbox from a pristine checkout. Test files and CI config are read-only to the implementer (changes escalate to the owner). A reviewer role on a different model sees diff and gate results, not the implementer's narrative. The host opens the pull request with a short-lived repo-scoped token; the agent never pushes to the default branch; a human merges.
8. **Spend.** Agents are pointed at our own gateway (`ANTHROPIC_BASE_URL`) so the existing reserve-then-settle guard applies; the vendor budget flag is a second belt. Settlement shares a transaction with the step checkpoint so a retry never double-charges.
9. **Who pays and which login.** Default is the owner's or client's own API key (or cloud credential) in the vault, billed to them, passed for one invocation. Subscriptions only through a local runner the user logs into themselves (we receive events and patches). A remote runtime the user alone controls is gated on written vendor confirmation. We never store Claude.ai or ChatGPT subscription tokens, and never fall back to our own key for another owner's job. Do not name anything "Claude Code".
10. **Durable execution.** Prefer a library that checkpoints into our Postgres. DBOS Transact is the candidate; Temporal the fallback. A one-day spike must show DBOS works on Python 3.14 and under RLS before commitment. Orchestration stays behind a thin interface; steps are idempotent. Tables: run, step, artifact (versioned, hashed), event log (append only).
11. **Regression suite from day one.** A fixed set of small private tasks run on every prompt or orchestration change, tracking pass rate, cost per task and detected test tampering. Fake model for logic tests, a small real-model suite nightly.
12. **Serial first.** One implementer per task. Parallel tasks (worktree each, unique ports, serialized merge) only in Phase 4.

## Phases and gates

| Phase | Ships | Gate to proceed |
|---|---|---|
| 1. Discovery and PRD (no code runs) | Intake chat, checklist BA agent, clarification markers, short PRD with IDs and Gherkin, approval record, project memory, regression evals | Pilot clients reach a signed PRD; late-surfacing requirements measured |
| 2. Design and plan | Tech-lead role, decision records, task graph with cost range, owner approves plan, durable workflow | Owner accepts plans without rewriting; estimate vs actual tracked |
| 3. One worker, one ticket | Sandbox provider, Claude Code adapter (API-key path), spend gateway, CI gate, reviewer role, PR delivery, human merge | Merge rate and rework on pilots; zero escapes in red-team suite |
| 4. Scale and breadth | Codex adapter, local runner, parallel tasks, deploy roles, hosted profile | Cost per merged task known; vendor terms confirmed in writing |

## Owner decisions needed

1. Who pays for model usage (recommended: client-supplied keys; Superaide is a workflow layer, not a capacity reseller).
2. What is promised on price and timeline (indicative ranges only vs paid discovery vs fixed price).
3. Liability and whether a human engineer signs off every merge (recommended: yes).
4. What clients are told about their data and which AI vendors see it.
5. First customer and scope (recommended: internal tools and simple web apps; payments, auth-heavy and regulated systems out of scope at first).
6. Hosted or self-hosted first (recommended: self-hosted).
7. Whether to approach Anthropic and OpenAI for written permission before the remote-runtime tier.

## Not decided here, needs verification

Anthropic's Agent SDK credit change status after mid-2026; current commercial-terms resale clauses; Codex SDK licensing for third-party products and cancel semantics; Gemini approval flags; Cursor API terms; DBOS on Python 3.14 and RLS; legal questions (residency, subprocessors, liability). Several vendor pages were read through summaries, so re-read exact wording before relying on them.

## Consequences

Phase 1 needs no code execution and no new infrastructure beyond tables and a chat flow, so it can ship first and be judged on real PRDs. Coding agents are treated as replaceable commodity workers. The cost is that the factory is slower to demo than a prompt-to-app builder, in exchange for a delivery path a client can trust.
