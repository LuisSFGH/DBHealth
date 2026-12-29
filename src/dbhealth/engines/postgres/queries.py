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
select queryid::text as queryid, {query_text} as query, calls,
       mean_exec_time as mean_ms, total_exec_time as total_ms
from {statements}
where dbid = (select oid from pg_database where datname = current_database())
  and calls >= %(min_calls)s
  and mean_exec_time > %(warning_ms)s
order by (mean_exec_time > %(critical_ms)s) desc, total_exec_time desc,
         queryid, userid, toplevel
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


_LITERALS = re.compile(
    r"(?P<dollar>\$(?:[A-Za-z_][A-Za-z_0-9]*)?\$).*?(?P=dollar)"
    r"|(?:[eE])?'(?:''|\\.|[^'\\])*'"
    r"|--[^\r\n]*|/\*.*?\*/",
    re.DOTALL,
)


def check(conn: psycopg.Connection, thresholds: Thresholds, *,
          show_query_text: bool = False) -> list[Finding]:
    extension = conn.execute(EXTENSION_SCHEMA).fetchone()
    if extension is None:
        raise CheckSkipped(
            "pg_stat_statements not installed",
            f"{PRELOAD_STEP} if that is not done yet, then {CREATE_STEP}.",
        )
    statement = SLOW_QUERIES.format(
        statements=sql.Identifier(extension["schema"], "pg_stat_statements"),
        query_text=sql.SQL("query" if show_query_text else "NULL::text"),
    )
    try:
        rows = conn.execute(statement, {
            "min_calls": thresholds.query_min_calls,
            "warning_ms": thresholds.query_warning_ms,
            "critical_ms": thresholds.query_critical_ms,
            "limit": thresholds.query_limit,
        }).fetchall()
    except psycopg.errors.ObjectNotInPrerequisiteState:
        raise CheckSkipped("pg_stat_statements not preloaded", f"{PRELOAD_STEP}.") from None
    return [evaluate(row, thresholds, show_query_text=show_query_text) for row in rows]


def evaluate(row: dict, thresholds: Thresholds, *, show_query_text: bool = False) -> Finding:
    """`row` is already over the warning limit."""
    critical = row["mean_ms"] > thresholds.query_critical_ms
    query = readable(row["query"]) if show_query_text else None
    identity = f"query {row['queryid'] or '(ID unavailable)'}"
    if query:
        identity += f": {query}"
    values = {
        "mean_ms": round(row["mean_ms"], 1),
        "total_ms": round(row["total_ms"], 1),
        "calls": row["calls"],
    }
    if show_query_text:
        values["query"] = query
    return Finding(
        engine="postgres",
        check="queries",
        severity=Severity.CRITICAL if critical else Severity.WARNING,
        object=row["queryid"] or "",
        message=f"mean {row['mean_ms']:,.0f} ms over {row['calls']:,} calls: {identity}",
        values=values,
        next_step=(
            "Look at its plan with EXPLAIN and typical values. "
            "EXPLAIN ANALYZE shows real times, but runs the statement."
        ),
    )


def readable(query: str | None) -> str:
    """Best-effort display only, not a security-grade SQL sanitizer."""
    # Hide quoted values (including URI credentials), dollar-quoted bodies and
    # comments. Unquoted/obfuscated values may still be sensitive.
    text = _LITERALS.sub(" *** ", query or "")
    text = " ".join(text.split())
    return _PASSWORD.sub(r"\1 ***", text)[:QUERY_TEXT_LENGTH]
