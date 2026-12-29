"""Indexes that take space but have never been scanned."""

import psycopg

from dbhealth.core.findings import Finding, Severity
from dbhealth.core.thresholds import Thresholds
from dbhealth.core.units import MB, format_size
from dbhealth.engines.postgres.runner import CheckSkipped

# Primary key, unique and exclusion indexes enforce rules even when no query
# reads them. Invalid indexes are a failed build, which is a different problem.
UNUSED_INDEXES = """
select format('%%I.%%I', s.schemaname, s.indexrelname) as index,
       format('%%I.%%I', s.schemaname, s.relname) as table,
       pg_relation_size(s.indexrelid) as size_bytes,
       (select extract(epoch from now() - stats_reset)::float8 / 86400
        from pg_stat_database where datname = current_database()) as stats_days
from pg_stat_user_indexes s
join pg_index i using (indexrelid)
where s.idx_scan = 0
  and i.indisvalid
  and not (i.indisprimary or i.indisunique or i.indisexclusion)
  and pg_relation_size(s.indexrelid) > %(min_bytes)s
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
    days = row["stats_days"]
    return Finding(
        engine="postgres",
        check="indexes",
        severity=severity_for(days, thresholds.index_min_stats_days),
        object=row["index"],
        message=f"{row['index']}: 0 scans {_period(days)}, {format_size(row['size_bytes'])}",
        values={
            "table": row["table"],
            "size_bytes": row["size_bytes"],
            "stats_days": None if days is None else round(days, 1),
        },
        next_step=(
            "Before dropping it, make sure it is not new, and check every replica too: "
            "each server counts only its own scans."
        ),
    )


def severity_for(stats_days: float | None, min_days: int) -> Severity:
    """A short or unknown history is not enough to call an index unused."""
    if stats_days is None or stats_days < min_days:
        return Severity.INFO
    return Severity.WARNING


def _period(days: float | None) -> str:
    if days is None:
        return "(collection start unknown)"
    if days < 1:
        return "in less than a day"
    whole = int(days)
    return f"in {whole} day{'' if whole == 1 else 's'}"
