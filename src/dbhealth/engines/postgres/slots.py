"""Replication slots: they keep WAL for a consumer, even one that never returns."""

import psycopg

from dbhealth.core.findings import Finding, Severity
from dbhealth.core.thresholds import Thresholds
from dbhealth.core.units import format_size
from dbhealth.engines.postgres.replication import severity_for

# Every login can read this view. Through jsonb, `synced` is simply NULL before
# PostgreSQL 17, which added it. On a standby, WAL ends at what it has received,
# or replayed if it restores from an archive.
SLOTS = """
select s.slot_name as name, s.slot_type as type, s.database, s.active, s.wal_status,
       coalesce((to_jsonb(s) ->> 'synced')::boolean, false) as synced,
       case when s.wal_status is distinct from 'lost' and s.restart_lsn is not null then
         greatest(0, pg_wal_lsn_diff(
           case when pg_is_in_recovery()
             then greatest(pg_last_wal_receive_lsn(), pg_last_wal_replay_lsn())
             else pg_current_wal_lsn() end,
           s.restart_lsn))
       end::bigint as held_bytes,
       s.safe_wal_size as safe_bytes,
       format('SELECT pg_drop_replication_slot(%L);', s.slot_name) as drop_command
from pg_replication_slots s
order by held_bytes desc nulls last, name
"""

LAGGING_STEP = (
    "Find out why its consumer falls behind. For a logical slot, also look for "
    "long transactions on this server."
)
SYNCED_STEP = "It is a copy of a slot on the primary. Look at that slot there."


def check(conn: psycopg.Connection, thresholds: Thresholds) -> list[Finding]:
    return evaluate(conn.execute(SLOTS).fetchall(), thresholds)


def evaluate(rows: list[dict], thresholds: Thresholds) -> list[Finding]:
    findings = []
    for row in rows:
        severity = _severity(row, thresholds)
        if severity is not None:
            findings.append(_finding(row, severity))
    return findings


def _severity(row: dict, thresholds: Thresholds) -> Severity | None:
    severity = severity_for(None, row["held_bytes"], thresholds)
    if severity is None and row["wal_status"] in ("unreserved", "lost"):
        severity = Severity.WARNING
    if severity is None and not _in_use(row):
        severity = Severity.INFO  # what it holds grows until someone looks at it
    return severity


def _in_use(row: dict) -> bool:
    # PostgreSQL keeps copies of failover slots on a standby; no consumer connects there.
    return row["active"] or row["synced"]


def _finding(row: dict, severity: Severity) -> Finding:
    kind = row["type"] + (f", database {row['database']}" if row["database"] else "")
    if row["synced"]:
        use = "is a copy of a slot on the primary"
    else:
        use = "is in use" if row["active"] else "is not in use"
    if row["wal_status"] == "lost":
        state = "lost WAL that its consumer still needed"
    elif row["held_bytes"] is None:
        state = "holds no WAL"
    else:
        state = f"holds back {format_size(row['held_bytes'])} of WAL"
        if row["wal_status"] == "unreserved":
            state += " and is about to lose what its consumer needs"
    return Finding(
        engine="postgres",
        check="slots",
        severity=severity,
        object=row["name"],
        message=f"slot {row['name']} ({kind}) {use} and {state}",
        values={
            "type": row["type"],
            "database": row["database"],
            "active": row["active"],
            "synced": row["synced"],
            "wal_status": row["wal_status"],
            "held_bytes": row["held_bytes"],
            "safe_bytes": row["safe_bytes"],
        },
        next_step=_next_step(row),
    )


def _next_step(row: dict) -> str:
    if row["synced"]:
        return SYNCED_STEP
    if row["wal_status"] == "lost":
        step = "Its consumer cannot continue and must be rebuilt."
        return step if row["active"] else f"{step} Then drop the slot: {row['drop_command']}"
    if row["active"]:
        return LAGGING_STEP
    return (
        "Reconnect its consumer, because the WAL it holds can fill the disk. If the consumer is "
        f"gone for good, drop the slot: {row['drop_command']} "
        "A consumer that returns after that must be rebuilt."
    )
