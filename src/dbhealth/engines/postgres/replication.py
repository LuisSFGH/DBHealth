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
       case when pg_last_wal_receive_lsn() is not null
             and pg_last_wal_replay_lsn() is not null then
         greatest(0, pg_wal_lsn_diff(pg_last_wal_receive_lsn(), pg_last_wal_replay_lsn()))
       end::bigint as lag_bytes,
       exists (select from pg_stat_wal_receiver) as receiving
"""

NEXT_STEP = (
    "Look on the replica for paused replay, long queries that hold replay back, "
    "and slow disk or network."
)


def check(conn: psycopg.Connection, thresholds: Thresholds, *,
          expected_replicas: tuple[str, ...] = ()) -> list[Finding]:
    if conn.execute("select pg_is_in_recovery() as standby").fetchone()["standby"]:
        findings = evaluate_standby(conn.execute(STANDBY).fetchone(), thresholds)
        if expected_replicas:
            findings.append(_finding(
                "", Severity.SKIPPED, "expected replicas can only be assessed on a primary",
                {}, "Run the check against the primary to verify the expected topology.",
            ))
        return findings
    return evaluate_primary(conn.execute(REPLICAS).fetchall(), thresholds, expected_replicas)


def evaluate_primary(rows: list[dict], thresholds: Thresholds,
                     expected_replicas: tuple[str, ...] = ()) -> list[Finding]:
    """Evaluate observed WAL senders and optionally detect absent replicas."""
    if any(row["state"] is None for row in rows):
        raise CheckSkipped(
            "this login cannot see the lag of the replicas", "Grant pg_monitor to this login."
        )
    findings = [
        _finding(name, Severity.WARNING, f"expected replica {name} is not connected",
                 {"connection_state": "missing"}, "Check the replica and its connectivity.")
        for name in sorted(set(expected_replicas) - {row["name"] for row in rows})
    ]
    if not rows and not findings:
        message = "no replicas connected; expected topology is unknown"
        return [_finding("", Severity.INFO, message, {"connection_state": "unknown"})]
    for row in rows:
        name = f"{row['name']} ({row['address']})" if row["address"] else row["name"]
        seconds, backlog, state = row["lag_seconds"], row["lag_bytes"], row["state"]
        # replay_lag is a recent measurement, not the current catch-up duration.
        if backlog == 0 and state == "streaming":
            findings.append(_finding(
                name, Severity.INFO, f"{name} is caught up (zero reported WAL backlog)",
                {"lag_seconds": None, "lag_bytes": 0, "recent_replay_seconds": seconds,
                 "connection_state": state},
            ))
        elif backlog == 0:
            findings.append(_finding(
                name, Severity.WARNING if state == "stopping" else Severity.SKIPPED,
                f"{name} is {state}; zero reported backlog does not establish a healthy connection",
                {"lag_seconds": None, "lag_bytes": 0, "recent_replay_seconds": seconds,
                 "connection_state": state}, NEXT_STEP,
            ))
        elif backlog is None:
            # Preserve any observed replay latency, but never infer zero backlog.
            severity = severity_for(seconds, None, thresholds) or Severity.SKIPPED
            message = f"{name} is {state}; WAL replay position is unknown"
            if seconds is not None:
                message += f" (recent replay latency {seconds:,.1f} s)"
            findings.append(_finding(
                name, severity, message,
                {"lag_seconds": seconds, "lag_bytes": None, "connection_state": state},
                NEXT_STEP,
            ))
            if severity != Severity.SKIPPED:
                findings.append(_finding(name, Severity.SKIPPED,
                    f"{name}: WAL backlog could not be assessed", {}, NEXT_STEP))
        else:
            finding = _lag_finding(name, seconds, backlog, thresholds, state=state)
            findings.append(finding)
    return findings


def evaluate_standby(row: dict, thresholds: Thresholds) -> list[Finding]:
    """Measure only locally received, unapplied WAL, not upstream lag."""
    name = "this standby"
    backlog = row["lag_bytes"]
    age = row["lag_seconds"]
    receiving = row["receiving"]
    values = {"lag_seconds": None, "lag_bytes": backlog,
              "last_replay_age_seconds": age, "receiving": receiving}
    if not receiving:
        # An archive-only standby may be legitimate, but upstream status is unknown.
        message = f"{name} is not receiving from a primary now; upstream lag is unknown"
        if backlog is not None:
            message += f" (local WAL backlog {format_size(backlog)})"
        severity = severity_for(None, backlog, thresholds) or Severity.SKIPPED
        findings = [_finding(name, severity, message, values,
                             "Check streaming connectivity or archive recovery.")]
        if severity != Severity.SKIPPED:
            findings.append(_finding(name, Severity.SKIPPED,
                "Upstream replication position is unavailable", {}, NEXT_STEP))
        return findings
    if backlog is None:
        return [_finding(name, Severity.SKIPPED, f"{name} has an unknown local WAL backlog",
                         values, NEXT_STEP)]
    if backlog == 0:
        return [_finding(name, Severity.INFO,
                         f"{name} is caught up with everything it received; upstream lag is not measured",
                         values)]
    severity = severity_for(None, backlog, thresholds)
    message = f"{name} has {format_size(backlog)} of received WAL waiting for replay"
    if age is not None:
        message += f"; last transaction replayed {age:,.1f} s ago (not a lag measurement)"
    return [_finding(name, severity or Severity.INFO, message, values, NEXT_STEP if severity else "")]


def severity_for(
    seconds: float | None, lag_bytes: int | None, thresholds: Thresholds
) -> Severity | None:
    """Either limit is enough: the time can stay low while a replica is stuck."""
    size_mb = None if lag_bytes is None else lag_bytes / MB
    if ((seconds is not None and seconds > thresholds.lag_critical_seconds) or
            (size_mb is not None and size_mb > thresholds.lag_critical_mb)):
        return Severity.CRITICAL
    if ((seconds is not None and seconds > thresholds.lag_warning_seconds) or
            (size_mb is not None and size_mb > thresholds.lag_warning_mb)):
        return Severity.WARNING
    return None


def _lag_finding(
    name: str, seconds: float | None, lag_bytes: int | None, thresholds: Thresholds,
    *, state: str = "streaming",
) -> Finding:
    severity = severity_for(seconds, lag_bytes, thresholds)
    if state == "stopping" and severity != Severity.CRITICAL:
        severity = Severity.WARNING
    parts = []
    if seconds is not None:
        parts.append((f"{seconds:,.0f} s" if seconds >= 10 else f"{seconds:.1f} s") + " recent replay latency")
    if lag_bytes is not None:
        parts.append(format_size(lag_bytes))
    if parts:
        message = f"{name} ({state}): {' and '.join(parts)} WAL backlog/latency"
    else:
        message = f"{name} is connected but does not report its position"
    return _finding(
        name,
        severity or Severity.INFO,
        message,
        {"lag_seconds": seconds, "lag_bytes": lag_bytes, "connection_state": state},
        NEXT_STEP if severity else "",
    )


def _finding(
    name: str, severity: Severity, message: str, values: dict, next_step: str = ""
) -> Finding:
    return Finding("postgres", "replication", severity, name, message, values, next_step)
