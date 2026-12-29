"""Slow queries, from pg_stat_statements."""

import re

import psycopg
from psycopg import sql

from dbhealth.core.findings import Finding, Severity
from dbhealth.core.thresholds import Thresholds
from dbhealth.engines.postgres.runner import CheckSkipped

QUERY_TEXT_LENGTH = 200

EXTENSION_SCHEMA = """
select n.nspname as schema
from pg_extension e join pg_namespace n on n.oid = e.extnamespace
where e.extname = 'pg_stat_statements'
"""

SLOW_QUERIES = sql.SQL("""
select queryid::text as queryid, query, calls,
       mean_exec_time as mean_ms, total_exec_time as total_ms
from {statements}
where dbid = (select oid from pg_database where datname = current_database())
  and calls >= %(min_calls)s
  and mean_exec_time > %(warning_ms)s
order by total_exec_time desc
limit %(limit)s
""")

PRELOAD_STEP = (
    "Add pg_stat_statements to shared_preload_libraries and restart the server"
)
CREATE_STEP = "run CREATE EXTENSION pg_stat_statements in this database"

# CREATE ROLE and similar statements are stored word for word, password included.
# Placeholders such as $1 are left alone.
_PASSWORD = re.compile(
    r"\b(password)(?:\s*=(?!\s*\$\d)|\s+(?=e?'|u&'|\$\D)).*", re.IGNORECASE | re.DOTALL
)


def check(conn: psycopg.Connection, thresholds: Thresholds) -> list[Finding]:
    extension = conn.execute(EXTENSION_SCHEMA).fetchone()
    if extension is None:
        raise CheckSkipped(
            "pg_stat_statements not installed",
            f"{PRELOAD_STEP} if that is not done yet, then {CREATE_STEP}.",
        )
    statement = SLOW_QUERIES.format(
        statements=sql.Identifier(extension["schema"], "pg_stat_statements")
    )
    try:
        rows = conn.execute(statement, {
            "min_calls": thresholds.query_min_calls,
            "warning_ms": thresholds.query_warning_ms,
            "limit": thresholds.query_limit,
        }).fetchall()
    except psycopg.errors.ObjectNotInPrerequisiteState:
        raise CheckSkipped("pg_stat_statements not preloaded", f"{PRELOAD_STEP}.") from None
    return [evaluate(row, thresholds) for row in rows]


def evaluate(row: dict, thresholds: Thresholds) -> Finding:
    """`row` is already over the warning limit."""
    critical = row["mean_ms"] > thresholds.query_critical_ms
    query = readable(row["query"])
    return Finding(
        engine="postgres",
        check="queries",
        severity=Severity.CRITICAL if critical else Severity.WARNING,
        object=row["queryid"] or "",
        message=f"mean {row['mean_ms']:,.0f} ms over {row['calls']:,} calls: {query}",
        values={
            "mean_ms": round(row["mean_ms"], 1),
            "total_ms": round(row["total_ms"], 1),
            "calls": row["calls"],
            "query": query,
        },
        next_step=(
            "Look at its plan with EXPLAIN and typical values. "
            "EXPLAIN ANALYZE shows real times, but runs the statement."
        ),
    )


def readable(query: str | None) -> str:
    """One line, without passwords, at most 200 characters."""
    text = " ".join((query or "").split())
    return _PASSWORD.sub(r"\1 ***", text)[:QUERY_TEXT_LENGTH]
