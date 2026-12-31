"""Slow SQL, from statements whose statistics are still in memory."""

from dbhealth.core.findings import Finding, Severity
from dbhealth.core.thresholds import Thresholds
from dbhealth.engines.oracle.rows import fetch

VIEWS = ("sys.v_$sqlstats", "sys.v_$sql", "sys.dba_users")

# V$SQLSTATS aggregates by SQL ID, not parsing schema. Exclude only IDs with
# exclusively Oracle-maintained cursors still visible. Mixed or unknown ownership
# must not hide application work; the aggregate cannot be split by account.
SLOW_QUERIES = """
with slow as (
  select /*+ materialize */ sql_id, executions as calls, last_active_time as last_active,
         elapsed_time / 1000 as total_ms,
         elapsed_time / 1000 / nullif(executions, 0) as mean_ms,
         px_servers_executions
  from sys.v_$sqlstats
  where executions >= :min_calls
    and elapsed_time / 1000 / nullif(executions, 0) > :warning_ms
), cursor_scope as (
  select q.sql_id,
         max(case when u.oracle_maintained = 'N' then 1 else 0 end) as has_app,
         max(case when u.oracle_maintained = 'Y' then 1 else 0 end) as has_system,
         max(case when u.oracle_maintained is null
                    or u.oracle_maintained not in ('Y', 'N') then 1 else 0 end) as has_unknown
  from sys.v_$sql q
  join slow s on s.sql_id = q.sql_id
  left join sys.dba_users u on u.username = q.parsing_schema_name
  group by q.sql_id
)
select slow.*,
       case when c.has_app = 1 and c.has_system = 1 then 'mixed'
            when c.has_app = 1 and c.has_unknown = 0 then 'application_observed'
            else 'unknown' end as cursor_scope
from slow
left join cursor_scope c on c.sql_id = slow.sql_id
where coalesce(c.has_app, 0) = 1
   or coalesce(c.has_system, 0) = 0
   or coalesce(c.has_unknown, 0) = 1
order by case when mean_ms > :critical_ms then 1 else 0 end desc,
         total_ms desc, slow.sql_id
fetch first :max_rows rows only
"""


def check(conn, thresholds: Thresholds) -> list[Finding]:
    return evaluate(fetch(conn, SLOW_QUERIES, {
        "min_calls": thresholds.query_min_calls,
        "warning_ms": thresholds.query_warning_ms,
        "critical_ms": thresholds.query_critical_ms,
        "max_rows": thresholds.query_limit,
    }), thresholds)


def evaluate(rows: list[dict], thresholds: Thresholds) -> list[Finding]:
    return [_finding(row, thresholds) for row in rows
            if row["mean_ms"] > thresholds.query_warning_ms]


def _finding(row: dict, thresholds: Thresholds) -> Finding:
    critical = row["mean_ms"] > thresholds.query_critical_ms
    parallel = row["px_servers_executions"]
    scope = row["cursor_scope"]
    last_active = row["last_active"]
    metric = "accumulated database elapsed time" if parallel else "database elapsed time"
    message = (
        f"mean {row['mean_ms']:,.0f} ms {metric} over {row['calls']:,} executions, "
        f"last active {last_active:%Y-%m-%d %H:%M}: SQL ID {row['sql_id']}"
        if last_active is not None else
        f"mean {row['mean_ms']:,.0f} ms {metric} over {row['calls']:,} executions, "
        f"last activity unknown: SQL ID {row['sql_id']}"
    )
    if scope == "mixed":
        message += " (application and Oracle-maintained cursors observed; aggregate statistics)"
    elif scope == "unknown":
        message += " (cursor ownership unknown; aggregate statistics)"
    if parallel:
        message += " (includes parallel workers; not wall-clock latency)"
    return Finding(
        engine="oracle",
        check="queries",
        severity=Severity.CRITICAL if critical else Severity.WARNING,
        object=row["sql_id"],
        message=message,
        values={
            "sql_id": row["sql_id"],
            "mean_ms": row["mean_ms"],
            "total_ms": row["total_ms"],
            "calls": row["calls"],
            "last_active": last_active.isoformat() if last_active is not None else None,
            "cursor_scope": scope,
            "px_servers_executions": parallel,
            "time_metric": "database_elapsed_per_execution",
            "includes_parallel_worker_time": bool(parallel),
        },
        next_step=(
            "Look at the plan it used: "
            f"SELECT * FROM TABLE(DBMS_XPLAN.DISPLAY_CURSOR('{row['sql_id']}'));"
        ),
    )
