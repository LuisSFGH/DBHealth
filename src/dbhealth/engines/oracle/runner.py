"""Run every check, whatever happens to the others."""

from collections.abc import Callable

import oracledb

from dbhealth.core.checks import CheckSkipped
from dbhealth.core.findings import Finding, Severity
from dbhealth.core.thresholds import Thresholds
from dbhealth.engines.oracle.checks import VIEWS, grants
from dbhealth.engines.oracle.connection import read_only_transaction
from dbhealth.engines.oracle.rows import fetch

Check = Callable[[oracledb.Connection, Thresholds], list[Finding]]

# Table or view does not exist, insufficient privileges, missing privilege on an
# object. Oracle uses the first for views that the login may not know about.
NO_ACCESS = {"ORA-00942", "ORA-01031", "ORA-41900"}
TIMED_OUT = {"DPY-4024", "ORA-03136", "ORA-03156"}


def run_checks(
    conn: oracledb.Connection, thresholds: Thresholds, checks: dict[str, Check],
    *, coverage: dict[str, str] | None = None,
) -> list[Finding]:
    findings = []
    for name, check in checks.items():
        status = "completed"
        try:
            with read_only_transaction(conn):
                result = check(conn, thresholds)
            findings += result
            if any(item.severity == Severity.SKIPPED for item in result):
                status = "partial"
        except CheckSkipped as skipped:
            status = "skipped"
            findings.append(_skipped(name, skipped.reason, skipped.next_step))
        except oracledb.Error as error:
            status = "skipped"
            findings.append(_skipped(name, one_line(error), _advice(name, error, conn)))
        if coverage is not None:
            coverage[name] = status
    return findings


def _advice(name: str, error: oracledb.Error, conn: oracledb.Connection) -> str:
    code = getattr(error.args[0], "full_code", "") if error.args else ""
    if code in NO_ACCESS and name in VIEWS:
        # The driver's login spelling may not be the actual database identifier.
        try:
            rows = fetch(conn, "select sys_context('userenv', 'session_user') as username from dual")
            username = rows[0]["username"] if rows else None
        except oracledb.Error:
            username = None
        if username:
            return f"Connect as SYS to the same container and run: {grants(name, username)}"
        return "Verify the monitoring account and grant SELECT on: " + ", ".join(VIEWS[name])
    if code in TIMED_OUT:
        return "Allow more time with --timeout SECONDS."
    return ""


def _skipped(check: str, reason: str, next_step: str) -> Finding:
    return Finding("oracle", check, Severity.SKIPPED, "", reason, {}, next_step)


def one_line(error: oracledb.Error) -> str:
    """The first line of the message; the others repeat it or link to the manual."""
    return (str(error).splitlines() or [type(error).__name__])[0].strip()
