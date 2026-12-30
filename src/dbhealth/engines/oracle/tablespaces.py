"""Tablespaces close to the largest size they may grow to."""

from dbhealth.core.findings import Finding, Severity
from dbhealth.core.thresholds import Thresholds
from dbhealth.core.units import format_size
from dbhealth.engines.oracle.rows import fetch

VIEWS = ("sys.dba_tablespaces", "sys.dba_tablespace_usage_metrics")

# The size in this view already counts autoextend. Undo and temporary tablespaces
# reuse their space, so a full one is normal; read-only ones never grow.
USAGE = """
select t.tablespace_name as name, m.used_percent as used_pct,
       m.used_space * t.block_size as used_bytes, m.tablespace_size * t.block_size as size_bytes
from sys.dba_tablespaces t
left join sys.dba_tablespace_usage_metrics m on m.tablespace_name = t.tablespace_name
where t.contents = 'PERMANENT' and t.status = 'ONLINE'
order by m.used_percent desc nulls last, t.tablespace_name
"""


def check(conn, thresholds: Thresholds) -> list[Finding]:
    return evaluate(fetch(conn, USAGE), thresholds)


def evaluate(rows: list[dict], thresholds: Thresholds) -> list[Finding]:
    findings = [
        _finding(row, thresholds) for row in rows
        if row["used_pct"] is not None and row["used_pct"] > thresholds.tablespace_warning_pct
    ]
    unknown = [row["name"] for row in rows if row["used_pct"] is None]
    if unknown:
        findings.append(Finding(
            "oracle", "tablespaces", Severity.SKIPPED, "",
            f"Oracle reports no usage for: {', '.join(unknown)}", {"tablespaces": unknown},
            "Run the check again later; new tablespaces can take a while to appear.",
        ))
    return findings


def _finding(row: dict, thresholds: Thresholds) -> Finding:
    critical = row["used_pct"] > thresholds.tablespace_critical_pct
    return Finding(
        engine="oracle",
        check="tablespaces",
        severity=Severity.CRITICAL if critical else Severity.WARNING,
        object=row["name"],
        message=(
            f"{row['name']}: {row['used_pct']:.0f}% of its "
            f"{format_size(row['size_bytes'])} maximum used"
        ),
        values={
            "used_pct": row["used_pct"],
            "used_bytes": row["used_bytes"],
            "size_bytes": row["size_bytes"],
        },
        next_step=(
            "Add a data file or raise MAXSIZE, after checking that the disk has room. "
            "When it is full, statements that need more space fail."
        ),
    )
