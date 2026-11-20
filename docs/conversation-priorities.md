# Several conversations at once (#481, first slice)

Ava can have many people waiting: strangers on Telegram and Slack, each one a conversation found by their immutable
platform identity. This slice gives the owner a prioritised view and keeps the decision in code.

- **Registry.** A read-only view over `reception_message` (open, recent rows), one entry per sender. No new table.
- **Priority** (`reception/priority.py`, `score`): the tier code gave the message (risky 30, urgent 20, normal 10,
  low 0), plus a reply deadline the sender gave and code parsed (inside 2 hours or passed +25, today +10), plus an
  overdue promise the owner made to that sender (`commitment`, +20), plus 1 point per 4 hours waited (max 8). Ties:
  the one who waited longest, then identity id. The model never ranks and never sees a score.
- **Interrupting.** At 20 points or more the entry is worth telling the owner about now; below, the line says it can
  wait for the briefing.
- **Owner prompt.** The "People waiting for the owner right now" line lists the top five in order, with fixed reasons
  written in code and a first name cut to letters. Nothing a stranger typed beyond that name.
- **Isolation.** Each receptionist turn holds one sender's history only; `test_three_senders_interleaved_never_see_each_other` proves it.

Not in this slice: rolling summaries with audience labels (#416), a per-owner queue and rate limits (#417), using the
score to decide when a push notification goes out. Tracked in follow-ups on #481.
