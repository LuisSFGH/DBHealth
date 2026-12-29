"""Table bloat: space a table occupies but does not need."""

import math

import psycopg
from psycopg import sql

from dbhealth.core.findings import Finding, Severity
from dbhealth.core.thresholds import Thresholds
from dbhealth.core.units import MB, format_size
from dbhealth.engines.postgres.runner import CheckSkipped

# Values up to this size, header included, are stored without alignment.
SHORT_VALUE = 127
# PostgreSQL cuts large values into chunks sized so that this many fill a page.
TOAST_CHUNKS_PER_PAGE = 4
PAGE_HEADER = 24

# Everything here comes from statistics, so it reads no table and waits for no lock.
#
# pg_stats holds a second set of rows (inherited) for parents, which describes
# the parent and its children together and does not belong here.
ESTIMATE = """
with stats as materialized (
  select schemaname, tablename, attname, null_frac, avg_width
  from pg_stats
  where not inherited
), tables as (
  select c.oid, n.nspname, c.relname, c.reltuples, c.relpages, c.reloptions
  from pg_class c
  join pg_namespace n on n.oid = c.relnamespace
  where c.relkind = 'r' and n.nspname !~ '^pg_' and n.nspname <> 'information_schema'
), columns as (
  select t.oid, count(*) = count(s.attname) as all_known,
         array_agg(s.null_frac::float8 order by a.attnum) as null_fracs,
         array_agg(s.avg_width order by a.attnum) as widths,
         array_agg(a.attlen::int order by a.attnum) as lengths,
         array_agg(case a.attalign when 'd' then 8 when 'i' then 4 when 's' then 2 else 1 end
                   order by a.attnum) as alignments
  from tables t
  join pg_attribute a on a.attrelid = t.oid and a.attnum > 0 and not a.attisdropped
  left join stats s on s.schemaname = t.nspname and s.tablename = t.relname
                   and s.attname = a.attname
  group by t.oid
)
select format('%I.%I', t.nspname, t.relname) as name, t.reltuples, t.relpages,
       has_table_privilege(t.oid, 'select') as readable,
       row_security_active(t.oid) as row_security,
       coalesce(c.all_known, false) and has_table_privilege(t.oid, 'select') as has_statistics,
       current_setting('block_size')::int as block_size,
       t.relpages::bigint * current_setting('block_size')::int as size_bytes,
       coalesce((select option_value::int from pg_options_to_table(t.reloptions)
                 where option_name = 'fillfactor'), 100) as fillfactor_setting,
       c.null_fracs, c.widths, c.lengths, c.alignments
from tables t
left join columns c on c.oid = t.oid
order by size_bytes desc, name
"""

# Large values are kept apart, in the TOAST table of their table. pg_class shows
# its number of chunks and pages to every login. VACUUM updates them, ANALYZE does
# not; the activity counters show whether one that was never vacuumed holds much.
TOAST = """
select format('%I.%I', n.nspname, c.relname) as name, t.reltuples as chunks, t.relpages,
       current_setting('block_size')::int as block_size,
       t.relpages::bigint * current_setting('block_size')::int as size_bytes,
       pg_stat_get_live_tuples(t.oid) + pg_stat_get_dead_tuples(t.oid) as counted_chunks
from pg_class c
join pg_namespace n on n.oid = c.relnamespace
join pg_class t on t.oid = c.reltoastrelid
where c.relkind = 'r' and n.nspname !~ '^pg_' and n.nspname <> 'information_schema'
order by size_bytes desc, name
"""

# Not to_regclass: it needs USAGE on the schema, which pg_monitor does not give.
FIND_TABLE = """
select c.oid, c.reltoastrelid as toast_oid, format('%%I.%%I', n.nspname, c.relname) as name,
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
select table_len as size_bytes, tuple_count, tuple_len, dead_tuple_percent, free_percent,
       current_setting('block_size')::int as block_size
from {pgstattuple}(%(oid)s::oid::regclass)
""")

GRANT_STEP = (
    "Grant SELECT only on the tables you want to estimate, or measure one table "
    "with --exact SCHEMA.TABLE. pg_read_all_data is broader and can read every table."
)
PROTECTED_STEP = (
    "Measure one table with --exact SCHEMA.TABLE. A login with BYPASSRLS can see the "
    "statistics, but also every row it has SELECT on."
)
REDUCE_STEP = (
    "Check that autovacuum keeps up with this table. VACUUM FULL or pg_repack gives the "
    "space back; VACUUM FULL blocks the table while it runs."
)


def check(conn: psycopg.Connection, thresholds: Thresholds) -> list[Finding]:
    """Estimate every ordinary table."""
    rows = conn.execute(ESTIMATE).fetchall()
    for row in rows:
        row["bloat_pct"] = estimated_pct(row) if row["has_statistics"] else None
    findings = evaluate_toast(conn.execute(TOAST).fetchall(), thresholds)
    try:
        return evaluate(rows, thresholds) + findings
    except CheckSkipped as skipped:
        if not findings:
            raise
        return [_skipped(skipped.reason, skipped.next_step), *findings]


def evaluate_toast(rows: list[dict], thresholds: Thresholds) -> list[Finding]:
    findings = []
    unknown = []
    for row in rows:
        if row["chunks"] < 0:
            size_mb = row["counted_chunks"] / TOAST_CHUNKS_PER_PAGE * row["block_size"] / MB
            if size_mb > thresholds.bloat_warning_mb:
                unknown.append(row)
            continue
        if row["relpages"] == 0:
            continue
        # The last chunk of a value is smaller, so the pages needed are at most this
        # many, and the bloat is at least what is left.
        needed = math.ceil(row["chunks"] / TOAST_CHUNKS_PER_PAGE)
        row["bloat_pct"] = max(0.0, 100 * (1 - needed / row["relpages"]))
        severity = severity_for(row["bloat_pct"], row["size_bytes"], thresholds)
        if severity is not None:
            findings.append(_finding(
                row, severity, "at least {:.0f}% estimated", REDUCE_STEP, storage="toast"
            ))
    if unknown:
        findings.append(_not_checked(
            unknown, "their TOAST storage has no statistics yet",
            "Run VACUUM on these tables. ANALYZE and VACUUM FULL do not collect these statistics.",
        ))
    return findings


def estimated_pct(row: dict) -> float:
    """Compare the pages a table has with the pages its rows should need."""
    if row["relpages"] == 0:
        return 0.0
    columns = zip(row["null_fracs"], row["widths"], row["lengths"], row["alignments"])
    needed = pages_needed(
        row["reltuples"], row_bytes(list(columns)), row["block_size"], row["fillfactor_setting"]
    )
    return max(0.0, 100 * (1 - needed / row["relpages"]))


def pages_needed(rows: float, row_size: float, block_size: int, fillfactor: int = 100) -> int:
    """Rows are not split over pages, so space too small for one more is not bloat."""
    usable = (block_size - PAGE_HEADER) * fillfactor / 100
    # The small addition is for sizes that fit exactly but come out a little larger.
    per_page = max(1, math.floor(usable / row_size + 1e-6))
    return math.ceil(rows / per_page)


def row_bytes(columns: list[tuple[float, int, int, int]]) -> float:
    """Average bytes a row takes in a page, including the gaps between its columns.

    Each column is (share of NULLs, average width, pg_attribute.attlen, alignment),
    in table order. PostgreSQL starts a column at a multiple of its alignment, so
    a bigint after a boolean leaves 7 bytes unused.
    """
    # 23 bytes of header, plus one bit per column if there are NULLs.
    has_nulls = any(null_frac > 0 for null_frac, *_ in columns)
    header = _padded(23 + (math.ceil(len(columns) / 8) if has_nulls else 0))
    data = 0.0
    # Where the next column can start, modulo 8, and how likely that is. NULLs
    # take no space, and text varies in length, so it is not always one place.
    offsets = [1.0] + [0.0] * 7
    for null_frac, width, length, alignment in columns:
        varies = length < 0
        if varies and width <= SHORT_VALUE:
            alignment = 1
        after = [chance * null_frac for chance in offsets]
        for offset, chance in enumerate(offsets):
            chance *= 1 - null_frac
            taken = -offset % alignment + width
            data += chance * taken
            if varies:
                after = [x + chance / 8 for x in after]
            else:
                after[(offset + taken) % 8] += chance
        offsets = after
    data += sum(chance * (-offset % 8) for offset, chance in enumerate(offsets))
    return 4 + header + data  # 4 for the page's item list


def _padded(size: float) -> int:
    return math.ceil(size / 8) * 8


def evaluate(rows: list[dict], thresholds: Thresholds) -> list[Finding]:
    # TRUNCATE sets reltuples back to -1 but leaves the old statistics behind.
    known = [row for row in rows if row["has_statistics"] and row["reltuples"] >= 0]
    unknown = [row for row in rows if not (row["has_statistics"] and row["reltuples"] >= 0)]
    unreadable = [row for row in unknown if row["reltuples"] > 0 and not row["readable"]]
    # pg_stats leaves out tables whose rows are filtered for this login.
    protected = [
        row for row in unknown
        if row["reltuples"] > 0 and row["readable"] and row["row_security"]
    ]
    # An empty table has no statistics even after ANALYZE.
    not_analyzed = [
        row for row in unknown
        if row["reltuples"] < 0
        or (row["readable"] and row["reltuples"] > 0 and not row["row_security"])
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
    if protected:
        findings.append(_not_checked(
            protected, "row-level security hides their statistics from this login", PROTECTED_STEP
        ))
    if not_analyzed:
        findings.append(_not_checked(
            not_analyzed, "they have incomplete or no current statistics", "Run ANALYZE and check column statistics settings."
        ))
    return findings


def check_exact(conn: psycopg.Connection, thresholds: Thresholds, table: str) -> list[Finding]:
    """Measure one table and its TOAST storage with pgstattuple, which reads all of both."""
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
    function = sql.Identifier(extension["schema"], "pgstattuple")
    main = _measure(conn, function, found["oid"])
    findings = [_measured(main, found["name"], found["fillfactor"], "main", thresholds)]
    if found["toast_oid"]:
        try:
            with conn.transaction():  # a savepoint: running out of time keeps the first result
                toast = _measure(conn, function, found["toast_oid"])
        except psycopg.errors.QueryCanceled:
            findings.append(_skipped(
                f"{found['name']}: its TOAST storage took too long to measure",
                "Allow more time with --timeout SECONDS.",
            ))
        else:
            if toast["size_bytes"] > 0:
                findings.append(_measured(toast, found["name"], 100, "toast", thresholds))
    return findings


def _measure(conn: psycopg.Connection, function: sql.Identifier, oid: int) -> dict:
    return conn.execute(MEASURE.format(pgstattuple=function), {"oid": oid}).fetchone()


def _measured(
    row: dict, name: str, fillfactor: int, storage: str, thresholds: Thresholds
) -> Finding:
    row = row | {"name": name, "fillfactor": fillfactor}
    row["excess_free_pct"] = excess_free_pct(row["free_percent"], fillfactor)
    row["bloat_pct"] = min(row["dead_tuple_percent"] + row["excess_free_pct"], _unneeded_pct(row))
    severity = severity_for(row["bloat_pct"], row["size_bytes"], thresholds)
    return _finding(
        row, severity or Severity.INFO, "{:.0f}% measured (adjusted estimate)",
        REDUCE_STEP if severity else "", storage=storage,
    )


def _unneeded_pct(row: dict) -> float:
    """Share of the pages that would go if the live rows were packed again."""
    if row["tuple_count"] == 0 or row["size_bytes"] == 0:
        return 100.0
    row_size = 4 + _padded(row["tuple_len"] / row["tuple_count"])
    needed = pages_needed(row["tuple_count"], row_size, row["block_size"], row["fillfactor"])
    return max(0.0, 100 * (1 - needed * row["block_size"] / row["size_bytes"]))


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


def _finding(row: dict, severity: Severity, share: str, next_step: str,
             *, storage: str = "main") -> Finding:
    values = {"bloat_pct": round(row["bloat_pct"], 1), "size_bytes": row["size_bytes"],
              "storage": storage,
              "method": "pgstattuple_adjusted" if "fillfactor" in row else "statistics_estimate"}
    part = " TOAST storage" if storage == "toast" else ""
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
            f"{row['name']}{part}: {share.format(row['bloat_pct'])}, {format_size(row['size_bytes'])}"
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


def _skipped(reason: str, next_step: str) -> Finding:
    return Finding("postgres", "bloat", Severity.SKIPPED, "", reason, {}, next_step)
