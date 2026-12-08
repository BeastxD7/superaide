"""Row-Level Security: Postgres itself keeps each agent instance's rows apart (ADR 0009 T1).

The app's own queries are the first line of defence; this is the second. Every table
with an `agent_id` column gets one policy: a row is visible, and may be written, only
when its `agent_id` equals the transaction's `app.agent_id` setting, which
`db/session.py` sets at the start of every transaction from the instance in scope.
With no setting, the comparison is NULL, so nothing is visible: a forgotten scope
fails closed instead of leaking.

Policies bind only roles that are neither superusers nor BYPASSRLS. The app connects
as such a role (`db/roles.py`); migrations run as the schema owner. FORCE makes the
policy apply to the owner too, so a test or tool connected as owner (but not
superuser) can't read across instances by accident.

A new table with `agent_id` must be added here and enabled in its migration
(`enable(op.get_bind(), ["new_table"])`); tests/tenancy/test_rls.py fails until it is.
"""

from __future__ import annotations

from collections.abc import Iterable

from sqlalchemy import Connection, text

POLICY = "instance_isolation"
SETTING = "app.agent_id"
TENANT_SETTING = "app.tenant_id"

# Per-instance data: isolated by agent_id.
TABLES: tuple[str, ...] = (
    "agent_state",
    "approval",
    "audit_log",
    "calendar_watch",  # Google Calendar push channels
    "channel_identity",
    "channel_invite",
    "consolidation_change",  # what the sleep job changed and the owner's undo, append-only (#415)
    "consolidation_run",  # the sleep job's pre-images (#50)
    "contact",
    "context",
    "document",
    "episode",  # conversation episodes (#50)
    "document_chunk",
    "recall_doc",  # the derived search index (#647)
    "recall_embedding",  # its vectors; outside the ORM like memory_embedding, only where pgvector exists
    "chunk_embedding",  # outside the ORM like memory_embedding; only where pgvector exists
    "event",
    "identity_link_event",
    "installed_skill",
    "integration_secret",  # each instance's own credentials (T3)
    "import_lease",  # third-party import leases (#133)
    "intention",
    "journal_setting",  # the decision journal ("Ava keeps score")
    "prediction",
    "mirror_note",  # "The Mirror"
    "mirror_setting",
    "job",
    "link_challenge",
    "llm_provider",
    "memory_embedding",  # outside the ORM metadata (context/vectors.py); only where pgvector exists
    "memory_import",  # memory passport imports
    "memory_item",
    "update_preview",  # replay before update (#110)
    "never_ask_topic",  # One Good Question (#121)
    "owner_question",
    "memory_origin",  # independent origins of a belief (#137)
    "memory_influence",  # which notes changed a reply (#122)
    "agreement_log",  # replies that judged the owner (#123)
    "emotional_use",  # relationship safety counter (#124)
    "playbook",  # Skill Ratchet (#120)
    "prompt_version",  # Overnight Tuner (#118)
    "model_role",
    "onboarding",
    "owner_model_price",
    "owner_preference",
    "person",
    "rehearsal_session",  # the rehearsal room (#58)
    "lesson",  # Ava School (#57)
    "push_send",  # web push (ADR 0011)
    "push_subscription",
    "spend_ledger",
    "escalation",  # triage (ADR 0010)
    "escalation_ack",
    "escalation_delivery",
    "action_log",  # hash-chained gateway log (#113)
    "mandate",  # signed narrowing tokens (#112)
    "mcp_pin",  # approved MCP tool hashes (#116)
    "mcp_server",  # the owner's MCP servers (#666)
    "skill_release",  # when each skill version was released, for the cooldown (#129)
    "skill_tombstone",  # retired skill names, reserved for good (#129)
    "skill_scan",  # scanner verdicts per skill version (#130)
    "skill_counter",  # allowlisted telemetry counters (#130)
    "skill_receipt",  # hash-chained outcome receipts (#131)
    "payout_entry",  # creator payout ledger, integer minor units, no money movement (#132)
    "skill_demotion",  # skill versions whose behaviour did not match the manifest (#130)
    "tool_trace",  # hashes of tool calls (#110)
    "identity_claim",  # unknown accounts matching a known name, awaiting the owner (#93)
    "triage_decision",
    "triage_label_vector",
    "triage_rule",
    "triage_settings",
    "reception_message",  # receptionist (ADR 0010 TR5)
    "visitor_question",  # a visitor question for the owner (#494)
    "booking_request",  # a visitor's request for time with the owner (#496)
    "standing_rule",  # what the owner declared Ava may say or must refuse (#486)
    "contact_handle",  # accounts the owner lists for a contact (#479)
    "friend_candidate",  # an account acknowledged as a contact's, awaiting the owner (#479, #504)
    "tour_progress",  # which guided tours the owner finished or skipped (#626)
    "reception_settings",
    "ask_link",  # the "Ask my Ava" link
    "ask_request",
    "ask_stat",
    "ambient_channel",  # channels the owner let Ava read in full (#509)
    "notification_delivery",  # pushes to the owner's Telegram or Slack and how they went (#491)
    "turn_timing",  # per-stage milliseconds of each message turn (#412)
    "presence_state",  # what the owner said about being reachable, with an end time (#495)
    "reply_draft",  # replies drafted for the owner to approve (#485)
    "commitment",  # promises with a person and a time, owner-private (#480)
    "takeover",  # the owner is handling a visitor conversation, Ava stays out of it (#493)
    "factory_project",  # software factory (ADR 0017, #728)
    "factory_run",
    "factory_step",
    "factory_artifact",
    "factory_artifact_version",  # immutable, hashed
    "factory_event",  # append-only
    "factory_approval",  # append-only
    "factory_memory",  # facts learned inside one project (ADR 0017, #733)
    "approval_event",  # counts and timings of approval cards, no text (#407)
)

# Tables that have agent_id but are read before an instance is known, to find it.
EXEMPT: dict[str, str] = {
    "instance_member": "which instances an account belongs to: read at sign-in, before a scope exists",
    "channel_endpoint": "which instance a bot or Slack install belongs to: read to route a message",
    "memory_socket_client": "which instance a Memory Socket token belongs to: read to route a call; holds no memory",
    "brain_share": "which instance a Glass brain share link belongs to: read to route a visitor; a token hash only",
    "ask_handle": "which instance a public Ask link belongs to: read to route a visitor; holds no content",
    "card_link": "which instance a short card link belongs to: read to route a recipient; no personal data",
}

_MATCH = f"agent_id = nullif(current_setting('{SETTING}', true), '')::uuid"


def _exists(conn: Connection, table: str) -> bool:
    return bool(conn.scalar(text("SELECT to_regclass(:t) IS NOT NULL"), {"t": table}))


def enable(conn: Connection, tables: Iterable[str] = TABLES) -> list[str]:
    """Turn the policy on for these tables (those that exist). Safe to run again."""
    done = []
    for table in tables:
        if not _exists(conn, table):
            continue
        conn.execute(text(f'ALTER TABLE "{table}" ENABLE ROW LEVEL SECURITY'))
        conn.execute(text(f'ALTER TABLE "{table}" FORCE ROW LEVEL SECURITY'))
        conn.execute(text(f'DROP POLICY IF EXISTS {POLICY} ON "{table}"'))
        conn.execute(text(f'CREATE POLICY {POLICY} ON "{table}" USING ({_MATCH}) WITH CHECK ({_MATCH})'))
        done.append(table)
    return done


def disable(conn: Connection, tables: Iterable[str] = TABLES) -> None:
    for table in tables:
        if not _exists(conn, table):
            continue
        conn.execute(text(f'DROP POLICY IF EXISTS {POLICY} ON "{table}"'))
        conn.execute(text(f'ALTER TABLE "{table}" NO FORCE ROW LEVEL SECURITY'))
        conn.execute(text(f'ALTER TABLE "{table}" DISABLE ROW LEVEL SECURITY'))


def set_scope_sql() -> str:
    """Sets both values for the current transaction only (safe with connection pools)."""
    return f"SELECT set_config('{SETTING}', :agent, true), set_config('{TENANT_SETTING}', :tenant, true)"
