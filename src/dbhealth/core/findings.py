"""What a check reports, and how reports are ordered and scored."""

from dataclasses import dataclass
from enum import Enum


class Severity(str, Enum):
    """Most severe first; sorting relies on this order."""

    CRITICAL = "CRITICAL"
    WARNING = "WARNING"
    INFO = "INFO"
    SKIPPED = "SKIPPED"


@dataclass(frozen=True)
class Finding:
    engine: str
    check: str
    severity: Severity
    object: str
    message: str
    values: dict
    next_step: str


_ORDER = {severity: position for position, severity in enumerate(Severity)}


def sort_findings(findings: list[Finding]) -> list[Finding]:
    """Most severe first; findings of equal severity keep their order."""
    return sorted(findings, key=lambda finding: _ORDER[finding.severity])


def exit_code(findings: list[Finding]) -> int:
    """2 for CRITICAL, 1 for WARNING, 4 for incomplete, otherwise 0."""
    severities = {finding.severity for finding in findings}
    if Severity.CRITICAL in severities:
        return 2
    if Severity.WARNING in severities:
        return 1
    if Severity.SKIPPED in severities:
        return 4
    return 0
