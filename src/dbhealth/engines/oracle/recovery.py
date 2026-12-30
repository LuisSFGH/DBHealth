"""Free space in the fast recovery area."""

from dbhealth.core.findings import Finding, Severity
from dbhealth.core.thresholds import Thresholds
from dbhealth.core.units import format_size
from dbhealth.engines.oracle.rows import fetch

VIEWS = ("sys.v_$recovery_file_dest",)

AREA = """
select name as location, space_limit as limit_bytes, space_used as used_bytes,
       space_reclaimable as reclaimable_bytes
from sys.v_$recovery_file_dest
"""


def check(conn, thresholds: Thresholds) -> list[Finding]:
    return evaluate(fetch(conn, AREA), thresholds)


def evaluate(rows: list[dict], thresholds: Thresholds) -> list[Finding]:
    rows = [row for row in rows if row["location"] and row["limit_bytes"]]
    if not rows:
        return [Finding(
            "oracle", "recovery", Severity.INFO, "",
            "no recovery area is configured, or it cannot be seen from this container", {},
            "If the database archives its redo logs elsewhere, watch the free space there.",
        )]
    return [found for row in rows if (found := _finding(row, thresholds))]


def _finding(row: dict, thresholds: Thresholds) -> Finding | None:
    # Oracle deletes files it no longer needs by itself when it wants the space.
    needed = row["used_bytes"] - row["reclaimable_bytes"]
    pct = 100 * needed / row["limit_bytes"]
    if pct <= thresholds.recovery_warning_pct:
        return None
    critical = pct > thresholds.recovery_critical_pct
    return Finding(
        engine="oracle",
        check="recovery",
        severity=Severity.CRITICAL if critical else Severity.WARNING,
        object=row["location"],
        message=(
            f"recovery area {row['location']}: {pct:.0f}% of {format_size(row['limit_bytes'])} "
            "used by files that Oracle cannot delete yet"
        ),
        values={
            "used_pct": pct,
            "limit_bytes": row["limit_bytes"],
            "used_bytes": row["used_bytes"],
            "reclaimable_bytes": row["reclaimable_bytes"],
        },
        next_step=(
            "Back up the archived logs so that they can be deleted, or raise "
            "DB_RECOVERY_FILE_DEST_SIZE if the disk has room. A database that cannot "
            "archive its redo logs stops accepting changes."
        ),
    )
