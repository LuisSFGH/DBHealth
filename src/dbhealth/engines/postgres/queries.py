"""Slow queries, from pg_stat_statements."""

import re
from datetime import timezone

import psycopg
from psycopg import sql

from dbhealth.core.findings import Finding, Severity
from dbhealth.core.thresholds import Thresholds
from dbhealth.engines.postgres.runner import CheckSkipped

QUERY_TEXT_LENGTH = 200

EXTENSION_SCHEMA = """
select n.nspname as schema, e.extversion as version,
       string_to_array(e.extversion, '.')::int[] < '{1,9}' as outdated
from pg_extension e join pg_namespace n on n.oid = e.extnamespace
where e.extname = 'pg_stat_statements'
"""

# Times are totals since the last reset, and the view does not say when a query
# last ran, so one that was fixed long ago is still listed. The reset command
# names one query in one database, for all users (0).
#
# This calls the function behind the view, which can leave the texts out. The view
# reads the texts of all databases, and fails if one is not valid in this encoding.
SLOW_QUERIES = sql.SQL("""
select queryid::text as queryid, query, calls,
       mean_exec_time as mean_ms, total_exec_time as total_ms,
       (select stats_reset from {info}) as stats_reset,
       case when queryid is not null then
         format('SELECT %%I.pg_stat_statements_reset(0, %%s, %%s);', {schema}, dbid, queryid)
       end as reset_command
from {statements}({show_text})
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


# Quoted names are matched so that a quote inside one does not count, and are kept.
# When it is unclear where a value ends, everything after it is hidden: a missing
# end, a comment inside a comment, or a backslash before the closing quote, whose
# meaning depends on standard_conforming_strings.
_LITERALS = re.compile(
    r"""
      (?P<name> "(?:""|[^"])*" )
    | (?P<dollar> \$(?:[^\W\d]\w*)?\$ ) (?: .*?(?P=dollar) | .* )
    | (?<![\w$]) [eE]'(?:''|\\.|[^'\\])*'
    | '(?:''|[^'\\]|\\(?!'))*'
    | '.*
    | --[^\r\n]*
    | /\*(?:(?!/\*|\*/).)*\*/
    | /\*.*
    """,
    re.DOTALL | re.VERBOSE,
)


def check(conn: psycopg.Connection, thresholds: Thresholds, *,
          show_query_text: bool = False) -> list[Finding]:
    extension = conn.execute(EXTENSION_SCHEMA).fetchone()
    if extension is None:
        raise CheckSkipped(
            "pg_stat_statements not installed",
            f"{PRELOAD_STEP} if that is not done yet, then {CREATE_STEP}.",
        )
    if extension["outdated"]:
        raise CheckSkipped(
            f"pg_stat_statements {extension['version']} is too old; version 1.9 or later is needed",
            "Run ALTER EXTENSION pg_stat_statements UPDATE in this database.",
        )
    statement = SLOW_QUERIES.format(
        statements=sql.Identifier(extension["schema"], "pg_stat_statements"),
        info=sql.Identifier(extension["schema"], "pg_stat_statements_info"),
        schema=sql.Literal(extension["schema"]),
        show_text=sql.Literal(show_query_text),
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
    since = row["stats_reset"].astimezone(timezone.utc)
    values = {
        "mean_ms": round(row["mean_ms"], 1),
        "total_ms": round(row["total_ms"], 1),
        "calls": row["calls"],
        "stats_since": since.isoformat(),
    }
    next_step = (
        "Look at its plan with EXPLAIN and typical values. "
        "EXPLAIN ANALYZE shows real times, but runs the statement."
    )
    if row["reset_command"]:
        next_step += (
            " If it is already fixed, a superuser can erase its statistics so that it is "
            f"judged afresh: {row['reset_command']}"
        )
    if show_query_text:
        values["query"] = query
    return Finding(
        engine="postgres",
        check="queries",
        severity=Severity.CRITICAL if critical else Severity.WARNING,
        object=row["queryid"] or "",
        message=f"mean {row['mean_ms']:,.0f} ms over {row['calls']:,} calls since {since:%Y-%m-%d}: {identity}",
        values=values,
        next_step=next_step,
    )


def readable(query: str | None) -> str:
    """Best-effort display only, not a security-grade SQL sanitizer."""
    # Hide quoted values (including URI credentials), dollar-quoted bodies and
    # comments. Unquoted/obfuscated values may still be sensitive.
    text = _LITERALS.sub(lambda found: found["name"] or " *** ", query or "")
    text = " ".join(text.split())
    return _PASSWORD.sub(r"\1 ***", text)[:QUERY_TEXT_LENGTH]
