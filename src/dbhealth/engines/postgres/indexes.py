"""Indexes that take space but have never been scanned."""

import psycopg

from dbhealth.core.findings import Finding, Severity
from dbhealth.core.thresholds import Thresholds
from dbhealth.core.units import MB, format_size
from dbhealth.engines.postgres.runner import CheckSkipped

# Primary key, unique and exclusion indexes enforce rules even when no query
# reads them. Invalid indexes are a failed build, which is a different problem.
#
# pg_relation_size waits while another session holds, or queues for, an exclusive
# lock on the index. Those indexes get the size from the last VACUUM or ANALYZE.
UNUSED_INDEXES = """
with locked as materialized (
  select relation from pg_locks
  where locktype = 'relation' and mode = 'AccessExclusiveLock'
    and database = (select oid from pg_database where datname = current_database())
), unused as materialized (
  select s.schemaname, s.indexrelname, s.relname,
         case when s.indexrelid in (select relation from locked)
           then c.relpages::bigint * current_setting('block_size')::int
           else pg_relation_size(s.indexrelid) end as size_bytes
  from pg_stat_user_indexes s
  join pg_index i using (indexrelid)
  join pg_class c on c.oid = s.indexrelid
  where s.idx_scan = 0
    and i.indisvalid
    and not (i.indisprimary or i.indisunique or i.indisexclusion)
)
select format('%%I.%%I', schemaname, indexrelname) as index,
       format('%%I.%%I', schemaname, relname) as table,
       size_bytes,
       (select extract(epoch from now() - stats_reset)::float8 / 86400
        from pg_stat_database where datname = current_database()) as database_stats_days
from unused
where size_bytes > %(min_bytes)s
order by size_bytes desc, index
"""


def check(conn: psycopg.Connection, thresholds: Thresholds) -> list[Finding]:
    if conn.execute("show track_counts").fetchone()["track_counts"] == "off":
        raise CheckSkipped(
            "index scans are not counted because track_counts is off",
            "Set track_counts = on and let statistics build up.",
        )
    rows = conn.execute(UNUSED_INDEXES, {"min_bytes": thresholds.index_min_mb * MB})
    return [evaluate(row, thresholds) for row in rows]


def evaluate(row: dict, thresholds: Thresholds) -> Finding:
    days = row["database_stats_days"]
    wanted = thresholds.index_min_stats_days
    early = days is not None and days < wanted
    next_step = (
        "Do not drop based on this snapshot. An index may be new or individually reset; "
        "collect its scan history and check every replica too."
    )
    if early:
        next_step = f"Wait until the statistics cover {wanted} days. {next_step}"
    return Finding(
        engine="postgres",
        check="indexes",
        severity=severity_for(days, thresholds.index_min_stats_days),
        object=row["index"],
        message=(
            f"{row['index']}: unused index candidate (0 recorded scans; {_period(days)}"
            f"{', too early to judge' if early else ''}), {format_size(row['size_bytes'])}"
        ),
        values={
            "table": row["table"],
            "size_bytes": row["size_bytes"],
            "database_stats_days": None if days is None else round(days, 1),
            "minimum_observation_days": wanted,
            "index_observation_days": None,
        },
        next_step=next_step,
    )


def severity_for(stats_days: float | None, min_days: int) -> Severity:
    """Database-wide statistics age does not establish index observation age."""
    return Severity.INFO


def _period(days: float | None) -> str:
    if days is None:
        return "database statistics start unknown"
    if days < 1:
        return "database statistics age less than a day"
    whole = int(days)
    return f"database statistics age {whole} day{'' if whole == 1 else 's'}"
