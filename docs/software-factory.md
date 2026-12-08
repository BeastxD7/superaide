# Software factory: from an idea to a signed-off PRD

Phase 1 of the software factory (ADR 0017) is in your workspace under **Software factory** (`/dashboard/factory`). It covers discovery and the requirements document (PRD). Planning, building in a sandbox, review and pull requests are **not built yet**; nothing on these pages writes or runs code.

## The path

1. **Start a project.** Give it a name. The analyst, an AI, opens an interview.
2. **Answer the interview.** Eight fixed topics: users, main flows, data, integrations, branding, non-functional needs, constraints, success measures. The progress bar and the list show which are covered. The analyst never gives prices or dates, and it cannot close a topic or end the interview for you: it only reports what you said, and the server checks the quote against your own words. A topic can be marked "not applicable" with a reason.
3. **Press "That's all".** The button stays off until every topic is covered and says which ones are still open. Only you can end the interview (the server refuses an early finish too).
4. **Draft the PRD.** The analyst writes plain-language requirements with stable IDs (`R-001`, `R-002`, ...), a way to check each one (Given/When/Then) and the assumptions it made. Anything it could not settle becomes a `[NEEDS CLARIFICATION]` question. IDs are assigned by the server and never change; a removed requirement keeps its number.
5. **Answer the open questions.** The PRD cannot be finalized while any question is open or a requirement has no check.
6. **Finalize, then approve.** Finalizing freezes the version you read. Approving records who signed, when, the version number and a short fingerprint (the first 8 characters of its SHA-256 hash).
7. **Changes after approval.** Edit the PRD afterwards (remove a requirement, draft again) and the signature stops counting: a banner says so, and you finalize and sign the new version.

## Where the rules live

The server decides what is enabled and why not (`GET /app/factory/projects/{id}/prd` returns the reason for each disabled button). The model proposes text; it never finalizes, signs or sets an ID. Only the owner who started a project can see it: another owner gets "not found".

## API

`GET/POST /app/factory/projects`, `GET /app/factory/projects/{id}/intake`, `POST .../intake/turn`, `POST .../intake/confirm`, `GET .../prd`, `POST .../prd/draft`, `POST .../prd/questions/{qid}/answer`, `POST .../prd/requirements/{rid}/retire`, `POST .../prd/finalize`, `GET .../baseline`, `POST .../approvals/prd-baseline`, `GET .../approvals`. The list is cursor-paged (ADR 0014).

## Learning it in the app

The page has a guided tour (the account menu's "Tour this page"). Tests: `e2e/tests/factory/` (set `E2E_BRAIN=1` for the full interview against a fake model).
