# Settings profiles: strict, standard, relaxed

One choice in Settings ("How careful should Ava be?") sets the checks below for you. Most owners never need the
individual switches. The choice is stored per owner, shown to the operator in the console (the instance picker in
Break glass and `GET /api/instances`) and every change is written to the audit log (`settings_profile_changed`, with the profile before and after).

## What each profile sets

<!-- profiles-table:start -->
| Switch | Strict | Standard | Relaxed |
| --- | --- | --- | --- |
| Brake when you approve very fast | on | on | off |
| Flag messages that name people outside your contacts | on | on | off |
| Second opinion when you ask Ava to judge your own idea | on | off | off |
<!-- profiles-table:end -->

Every one of these can only add a check. Relaxed adds none; it is what the server did before profiles existed.

## What no profile can change (floors, enforced in code)

- Who someone is: people are known only by their platform id, never by a name in a message.
- What a sender may see: memories are filtered by audience inside the database query.
- Anything that sends or changes something waits for the owner's yes.
- An approval runs only the content the owner saw (`APPROVAL_BINDING`, strict by default, is the operator's setting).

Two related things stay separate on purpose: how long a request waits for a yes is the owner's own choice under
"Reminders and approvals" (`approval_ttl_hours`), and whether Ava may propose creating accounts, profiles or public
posts at all is the operator's `FOOTPRINT_GUARD_ENABLED`.

## Who decides each switch

A switch is on when the server operator turned it on in the server settings (`RUBBER_STAMP_BRAKE_ENABLED`,
`FOOTPRINT_GUARD_ENABLED`, `SECOND_OPINION_ENABLED`; a profile never switches that off), or when the owner's profile has
it on. An owner who has not chosen (accounts from before profiles) keeps exactly the server's values, so nothing
changes on upgrade. New owners start on Standard. Settings, under "Advanced", shows each switch and who decides it.

## Try it

`GET /app/profile` lists the profiles and what is in force; `PUT /app/profile {"profile": "strict"}` changes it.
