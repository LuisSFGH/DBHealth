"""Slow SQL, from the statements that are still in memory."""

from dbhealth.core.findings import Finding, Severity
from dbhealth.core.thresholds import Thresholds
from dbhealth.engines.oracle.rows import fetch

VIEWS = ("sys.v_$sqlstats", "sys.v_$sql", "sys.dba_users")

# Oracle's own accounts run SQL in the background; it is left out. V$SQLSTATS does
# not know the account, and V$SQL is slow to read in full, so it is asked only
# about the statements that are slow.
SLOW_QUERIES = """
with slow as (
  select /*+ materialize */ sql_id, executions as calls, last_active_time as last_active,
         elapsed_time / 1000 as total_ms,
         elapsed_time / 1000 / nullif(executions, 0) as mean_ms
  from sys.v_$sqlstats
  where executions >= :min_calls
    and elapsed_time / 1000 / nullif(executions, 0) > :warning_ms
)
select slow.*
from slow
where not exists (
  select 1 from sys.v_$sql q
  join sys.dba_users u on u.username = q.parsing_schema_name
  where q.sql_id = slow.sql_id and u.oracle_maintained = 'Y'
)
order by total_ms desc, sql_id
fetch first :max_rows rows only
"""


def check(conn, thresholds: Thresholds) -> list[Finding]:
    return evaluate(fetch(conn, SLOW_QUERIES, {
        "min_calls": thresholds.query_min_calls,
        "warning_ms": thresholds.query_warning_ms,
        "max_rows": thresholds.query_limit,
    }), thresholds)


def evaluate(rows: list[dict], thresholds: Thresholds) -> list[Finding]:
    return [_finding(row, thresholds) for row in rows
            if row["mean_ms"] > thresholds.query_warning_ms]


def _finding(row: dict, thresholds: Thresholds) -> Finding:
    critical = row["mean_ms"] > thresholds.query_critical_ms
    return Finding(
        engine="oracle",
        check="queries",
        severity=Severity.CRITICAL if critical else Severity.WARNING,
        object=row["sql_id"],
        message=(
            f"mean {row['mean_ms']:,.0f} ms over {row['calls']:,} executions, "
            f"last active {row['last_active']:%Y-%m-%d %H:%M}: SQL ID {row['sql_id']}"
        ),
        values={
            "sql_id": row["sql_id"],
            "mean_ms": row["mean_ms"],
            "total_ms": row["total_ms"],
            "calls": row["calls"],
            "last_active": row["last_active"].isoformat(),  # in the time of the server
        },
        next_step=(
            "Look at the plan it used: "
            f"SELECT * FROM TABLE(DBMS_XPLAN.DISPLAY_CURSOR('{row['sql_id']}'));"
        ),
    )
