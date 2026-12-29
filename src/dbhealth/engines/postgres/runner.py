"""Run every check, whatever happens to the others."""

from collections.abc import Callable

import psycopg

from dbhealth.core.findings import Finding, Severity
from dbhealth.core.thresholds import Thresholds

Check = Callable[[psycopg.Connection, Thresholds], list[Finding]]


class CheckSkipped(Exception):
    """A check cannot run here; says why and what would make it work."""

    def __init__(self, reason: str, next_step: str):
        super().__init__(reason)
        self.reason = reason
        self.next_step = next_step


def run_checks(
    conn: psycopg.Connection, thresholds: Thresholds, checks: dict[str, Check]
) -> list[Finding]:
    findings = []
    for name, check in checks.items():
        try:
            findings += check(conn, thresholds)
        except CheckSkipped as skipped:
            findings.append(_skipped(name, skipped.reason, skipped.next_step))
        except psycopg.errors.QueryCanceled as error:
            findings.append(
                _skipped(name, _one_line(error), "Allow more time with --timeout SECONDS.")
            )
        except psycopg.Error as error:
            findings.append(_skipped(name, _one_line(error), ""))
    return findings


def _skipped(check: str, reason: str, next_step: str) -> Finding:
    return Finding("postgres", check, Severity.SKIPPED, "", reason, {}, next_step)


def _one_line(error: psycopg.Error) -> str:
    text = error.diag.message_primary or str(error) or type(error).__name__
    return " ".join(text.split())
