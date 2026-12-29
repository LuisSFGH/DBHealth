"""Table bloat: space a table occupies but does not need."""

import psycopg
from psycopg import sql

from dbhealth.core.findings import Finding, Severity
from dbhealth.core.thresholds import Thresholds
from dbhealth.core.units import MB, format_size
from dbhealth.engines.postgres.runner import CheckSkipped

# Compares the pages a table has with the pages its rows should need, from
# statistics alone, so it reads no table and waits for no lock.
#
# A row takes 4 bytes in the page's item list, a 23-byte header plus one bit
# per column if there are NULLs, and its data; both parts are padded to 8 bytes.
# A page loses 24 bytes to its own header.
#
# pg_stats holds a second set of rows (inherited) for parents, which describes
# the parent and its children together and does not belong here.
ESTIMATE = """
with widths as (
  select schemaname, tablename, sum((1 - null_frac) * avg_width) as data_width,
         bool_or(null_frac > 0) as has_nulls, count(*) as cols
  from pg_stats
  where not inherited
  group by 1, 2
), tables as (
  select format('%I.%I', n.nspname, c.relname) as name,
         c.reltuples, c.relpages, w.data_width,
         current_setting('block_size')::int as block_size,
         has_table_privilege(c.oid, 'select') as readable,
         (select count(*) from pg_attribute a
          where a.attrelid = c.oid and a.attnum > 0 and not a.attisdropped) as table_cols,
         w.cols as known_cols,
         coalesce((select option_value::int from pg_options_to_table(c.reloptions)
                   where option_name = 'fillfactor'), 100) as fillfactor,
         4 + ceil((23 + case when w.has_nulls then ceil(w.cols / 8.0) else 0 end) / 8.0) * 8
           + ceil(w.data_width / 8.0) * 8 as row_bytes
  from pg_class c
  join pg_namespace n on n.oid = c.relnamespace
  left join widths w on w.schemaname = n.nspname and w.tablename = c.relname
  where c.relkind = 'r' and n.nspname !~ '^pg_' and n.nspname <> 'information_schema'
)
select name, reltuples, readable, (data_width is not null and known_cols = table_cols and readable) as has_statistics,
       relpages::bigint * block_size as size_bytes,
       case when relpages = 0 then 0 else
         greatest(0, 100 * (1 -
           ceil(reltuples * row_bytes / ((block_size - 24) * fillfactor / 100.0)) / relpages))
       end::float8 as bloat_pct
from tables
order by size_bytes desc, name
"""

# Not to_regclass: it needs USAGE on the schema, which pg_monitor does not give.
FIND_TABLE = """
select c.oid, format('%%I.%%I', n.nspname, c.relname) as name,
       coalesce((select option_value::int from pg_options_to_table(c.reloptions)
                 where option_name = 'fillfactor'), 100) as fillfactor
from pg_class c
join pg_namespace n on n.oid = c.relnamespace,
     parse_ident(%(table)s) as part
where c.relkind in ('r', 'm')
  and c.relname = part[cardinality(part)]
  and case cardinality(part)
        when 1 then false
        when 2 then n.nspname = part[1]
        else false
      end
"""

EXTENSION_SCHEMA = """
select n.nspname as schema
from pg_extension e join pg_namespace n on n.oid = e.extnamespace
where e.extname = 'pgstattuple'
"""

MEASURE = sql.SQL("""
select table_len as size_bytes, dead_tuple_percent, free_percent
from {pgstattuple}(%(oid)s::oid::regclass)
""")

GRANT_STEP = (
    "Grant SELECT only on the tables you want to estimate, or measure one table "
    "with --exact SCHEMA.TABLE. pg_read_all_data is broader and can read every table."
)
REDUCE_STEP = (
    "Check that autovacuum keeps up with this table. VACUUM FULL or pg_repack gives the "
    "space back; VACUUM FULL blocks the table while it runs."
)


def check(conn: psycopg.Connection, thresholds: Thresholds) -> list[Finding]:
    """Estimate every ordinary table."""
    return evaluate(conn.execute(ESTIMATE).fetchall(), thresholds)


def evaluate(rows: list[dict], thresholds: Thresholds) -> list[Finding]:
    # TRUNCATE sets reltuples back to -1 but leaves the old statistics behind.
    known = [row for row in rows if row["has_statistics"] and row["reltuples"] >= 0]
    unknown = [row for row in rows if not (row["has_statistics"] and row["reltuples"] >= 0)]
    unreadable = [row for row in unknown if row["reltuples"] > 0 and not row["readable"]]
    # An empty table has no statistics even after ANALYZE.
    not_analyzed = [
        row for row in unknown
        if row["reltuples"] < 0 or (row["readable"] and row["reltuples"] > 0)
    ]
    if unreadable and not known:
        raise CheckSkipped("this login cannot see the statistics of any table", GRANT_STEP)

    findings = []
    for row in known:
        severity = severity_for(row["bloat_pct"], row["size_bytes"], thresholds)
        if severity is not None:
            findings.append(_finding(row, severity, "~{:.0f}% estimated", REDUCE_STEP))
    if unreadable:
        findings.append(_not_checked(unreadable, "this login cannot read them", GRANT_STEP))
    if not_analyzed:
        findings.append(_not_checked(
            not_analyzed, "they have incomplete or no current statistics", "Run ANALYZE and check column statistics settings."
        ))
    return findings


def check_exact(conn: psycopg.Connection, thresholds: Thresholds, table: str) -> list[Finding]:
    """Measure one table with pgstattuple, which reads all of it."""
    extension = conn.execute(EXTENSION_SCHEMA).fetchone()
    if extension is None:
        raise CheckSkipped(
            "pgstattuple not installed", "Run CREATE EXTENSION pgstattuple in this database."
        )
    try:
        found = conn.execute(FIND_TABLE, {"table": table}).fetchone()
    except psycopg.errors.InvalidParameterValue:  # not a well-formed name
        found = None
    if found is None:
        raise CheckSkipped(
            f"no ordinary table named {table}",
            'Give SCHEMA.TABLE, with double quotes around names such as "Order Items". '
            "For a partitioned table, name one partition.",
        )
    statement = MEASURE.format(pgstattuple=sql.Identifier(extension["schema"], "pgstattuple"))
    row = conn.execute(statement, {"oid": found["oid"]}).fetchone() | {
        "name": found["name"], "fillfactor": found["fillfactor"]
    }
    row["excess_free_pct"] = excess_free_pct(row["free_percent"], row["fillfactor"])
    row["bloat_pct"] = min(100.0, row["dead_tuple_percent"] + row["excess_free_pct"])
    severity = severity_for(row["bloat_pct"], row["size_bytes"], thresholds)
    return [_finding(
        row, severity or Severity.INFO, "{:.0f}% measured (adjusted estimate)",
        REDUCE_STEP if severity else ""
    )]


def excess_free_pct(free_pct: float, fillfactor: int) -> float:
    """Approximate free space beyond the intentional page reserve."""
    return max(0.0, free_pct - (100 - fillfactor))


def severity_for(pct: float, size_bytes: int, thresholds: Thresholds) -> Severity | None:
    """Both the share and the size must be over the limit."""
    size_mb = size_bytes / MB
    if pct > thresholds.bloat_critical_pct and size_mb > thresholds.bloat_critical_mb:
        return Severity.CRITICAL
    if pct > thresholds.bloat_warning_pct and size_mb > thresholds.bloat_warning_mb:
        return Severity.WARNING
    return None


def _finding(row: dict, severity: Severity, share: str, next_step: str) -> Finding:
    values = {"bloat_pct": round(row["bloat_pct"], 1), "size_bytes": row["size_bytes"],
              "method": "pgstattuple_adjusted" if "fillfactor" in row else "statistics_estimate"}
    if "fillfactor" in row:
        values.update({
            "fillfactor": row["fillfactor"],
            "dead_tuple_pct": round(row["dead_tuple_percent"], 1),
            "free_pct": round(row["free_percent"], 1),
            "excess_free_pct": round(row["excess_free_pct"], 1),
        })
    return Finding(
        engine="postgres",
        check="bloat",
        severity=severity,
        object=row["name"],
        message=(
            f"{row['name']}: {share.format(row['bloat_pct'])}, {format_size(row['size_bytes'])}"
        ),
        values=values,
        next_step=next_step,
    )


def _not_checked(rows: list[dict], reason: str, next_step: str) -> Finding:
    return Finding(
        engine="postgres",
        check="bloat",
        severity=Severity.SKIPPED,
        object="",
        message=f"{len(rows)} table{'' if len(rows) == 1 else 's'} not checked: {reason}",
        values={"tables": len(rows)},
        next_step=next_step,
    )
