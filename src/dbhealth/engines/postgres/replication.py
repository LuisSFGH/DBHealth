"""Replication lag, seen from the primary or from a standby."""

import psycopg

from dbhealth.core.findings import Finding, Severity
from dbhealth.core.thresholds import Thresholds
from dbhealth.core.units import MB, format_size
from dbhealth.engines.postgres.runner import CheckSkipped

# A running pg_basebackup is listed here too, but it is not a replica.
REPLICAS = """
select application_name as name, host(client_addr) as address, state,
       extract(epoch from replay_lag)::float8 as lag_seconds,
       pg_wal_lsn_diff(pg_current_wal_lsn(), replay_lsn)::bigint as lag_bytes
from pg_stat_replication
where state is distinct from 'backup'
order by name, address
"""

# After a restart the receive position can start a little before the replay one.
# It is NULL on a standby that has not streamed since it started, and greatest()
# would turn that NULL into 0, which reads as caught up.
STANDBY = """
select extract(epoch from now() - pg_last_xact_replay_timestamp())::float8 as lag_seconds,
       case when pg_last_wal_receive_lsn() is not null then
         greatest(0, pg_wal_lsn_diff(pg_last_wal_receive_lsn(), pg_last_wal_replay_lsn()))
       end::bigint as lag_bytes,
       exists (select from pg_stat_wal_receiver) as receiving
"""

NEXT_STEP = (
    "Look on the replica for paused replay, long queries that hold replay back, "
    "and slow disk or network."
)


def check(conn: psycopg.Connection, thresholds: Thresholds) -> list[Finding]:
    if conn.execute("select pg_is_in_recovery() as standby").fetchone()["standby"]:
        return evaluate_standby(conn.execute(STANDBY).fetchone(), thresholds)
    return evaluate_primary(conn.execute(REPLICAS).fetchall(), thresholds)


def evaluate_primary(rows: list[dict], thresholds: Thresholds) -> list[Finding]:
    """One finding per connected replica."""
    if not rows:
        message = "no replicas connected; a disconnected replica is not visible to this check"
        return [_finding("", Severity.INFO, message, {})]
    if any(row["state"] is None for row in rows):
        raise CheckSkipped(
            "this login cannot see the lag of the replicas", "Grant pg_monitor to this login."
        )
    findings = []
    for row in rows:
        name = f"{row['name']} ({row['address']})" if row["address"] else row["name"]
        findings.append(_lag_finding(name, row["lag_seconds"], row["lag_bytes"], thresholds))
    return findings


def evaluate_standby(row: dict, thresholds: Thresholds) -> list[Finding]:
    name = "this standby"
    # The time since the last replayed transaction also grows while the primary
    # is idle, so it only means lag when something is waiting to be replayed.
    if row["lag_bytes"] == 0:
        message = f"{name} is caught up with everything it received"
        if not row["receiving"]:
            message += ", but it is not receiving from a primary now"
        return [_finding(name, Severity.INFO, message, {"lag_seconds": 0, "lag_bytes": 0})]
    if row["lag_bytes"] is None:
        return [_not_streaming(name, row["lag_seconds"], thresholds)]
    return [_lag_finding(name, row["lag_seconds"], row["lag_bytes"], thresholds)]


def _not_streaming(name: str, seconds: float | None, thresholds: Thresholds) -> Finding:
    """Only the time is known, and an idle primary looks the same as real lag."""
    severity = severity_for(seconds, None, thresholds) or Severity.INFO
    if seconds is None:
        last = "it has not replayed any transaction since it started"
    else:
        last = (f"its last replayed transaction was {seconds:,.0f} s ago, "
                "which is normal only if the primary is idle")
    return _finding(
        name,
        severity,
        f"{name} is not streaming from a primary; {last}",
        {"lag_seconds": seconds, "lag_bytes": None},
        "Check primary_conninfo, or restore_command if it restores from an archive.",
    )


def severity_for(
    seconds: float | None, lag_bytes: int | None, thresholds: Thresholds
) -> Severity | None:
    """Either limit is enough: the time can stay low while a replica is stuck."""
    seconds = seconds or 0
    size_mb = (lag_bytes or 0) / MB
    if seconds > thresholds.lag_critical_seconds or size_mb > thresholds.lag_critical_mb:
        return Severity.CRITICAL
    if seconds > thresholds.lag_warning_seconds or size_mb > thresholds.lag_warning_mb:
        return Severity.WARNING
    return None


def _lag_finding(
    name: str, seconds: float | None, lag_bytes: int | None, thresholds: Thresholds
) -> Finding:
    severity = severity_for(seconds, lag_bytes, thresholds)
    parts = []
    if seconds is not None:
        parts.append(f"{seconds:,.0f} s" if seconds >= 10 else f"{seconds:.1f} s")
    if lag_bytes is not None:
        parts.append(format_size(lag_bytes))
    if parts:
        message = f"{name} is {' and '.join(parts)} behind"
    else:
        message = f"{name} is connected but does not report its position"
    return _finding(
        name,
        severity or Severity.INFO,
        message,
        {"lag_seconds": seconds, "lag_bytes": lag_bytes},
        NEXT_STEP if severity else "",
    )


def _finding(
    name: str, severity: Severity, message: str, values: dict, next_step: str = ""
) -> Finding:
    return Finding("postgres", "replication", severity, name, message, values, next_step)
