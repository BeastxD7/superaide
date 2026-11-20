# Several conversations at once (#481, first slice)

Ava can have many people waiting: strangers on Telegram and Slack, each one a conversation found by their immutable
platform identity. This slice gives the owner a prioritised view and keeps every decision in code.

- **Registry.** A read-only view over `reception_message` (open rows), one entry per sender. No new table.
- **Priority** (`reception/priority.py`, `score`, `rank_groups`): the tier code assigned the message dominates
  (risky 300, urgent 200, normal 100, low 0). Inside a tier, bonuses that add up to less than 100 order the
  senders: a reply deadline the sender gave and code parsed (inside 2 hours or passed +25, today +10), an overdue
  promise the owner made to that sender (`commitment`, +20) and 1 point per 4 hours waited (max 8). A deadline is
  the sender's own claim, so it can never lift them over a tier. Ties: the one who waited longest, then identity id.
  The model never ranks and never sees a score.
- **Interrupting.** An entry is worth telling the owner about now only when code gave it the risky or urgent tier, or
  the owner's own promise to it is overdue. Everything else says "can wait for the briefing". A sender's typed
  deadline or claimed urgency never decides this.
- **One order.** The owner's "People waiting for the owner right now" line (top five, fixed reasons written in
  code, first name cut to letters, nothing else a stranger typed) and the "While you were away" briefing (#485) both
  use `rank_groups`. The line only counts messages from the last 30 days as waiting; the briefing lists older open
  ones too, still by tier.
- **Isolation.** Each receptionist turn holds one sender's history only;
  `test_three_senders_interleaved_never_see_each_other` proves it for three interleaved senders.

Not in this slice (follow-ups on #481): rolling summaries with audience labels (#416), a per-owner queue and rate
limits (#417), using the interrupt flag to drive push notifications, and an offline three-sender eval scenario.

In a channel or thread others can read (a shared turn) the owner prompt does not carry the line at all (`OwnerTurn.system()` returns early for shared turns, so the
`private=not self.shared` argument is defense in depth, unreachable today); the helper
also has a `private=False` mode that keeps names and order and drops every reason (tier, deadline, the overdue
promise), which the loop passes as defense in depth. Reasons are owner-private; widening that is the owner's decision.
