"""Turn findings and check coverage into human-readable or versioned JSON reports."""

import json
from collections import Counter
from dataclasses import asdict

from dbhealth.core.findings import Finding, Severity, exit_code, sort_findings

JSON_VERSION = 2
_SEVERITY_WIDTH = 8
_CHECK_WIDTH = 11
_STATUS = {0: "HEALTHY", 1: "WARNING", 2: "CRITICAL", 4: "INCOMPLETE"}


def render_text(findings: list[Finding], coverage: dict[str, str] | None = None) -> str:
    lines = []
    for finding in sort_findings(findings):
        severity = finding.severity.value.ljust(_SEVERITY_WIDTH)
        check = finding.check.ljust(_CHECK_WIDTH)
        lines.append(f"{severity}  {check}  {finding.message}")
        if finding.next_step:
            lines.append(" " * (_SEVERITY_WIDTH + 2) + finding.next_step)
    incomplete = any(x.severity == Severity.SKIPPED for x in findings)
    if coverage is not None:
        incomplete |= any(value != "completed" for value in coverage.values())
    if incomplete:
        lines.append("Assessment incomplete: one or more checks could not fully run.")
    elif exit_code(findings) == 0:
        lines.append("No problems found." if not findings else "No problems found in the checks that ran.")
    if coverage is not None:
        completed = sum(value == "completed" for value in coverage.values())
        lines.append(f"Checks completed: {completed}/{len(coverage)}.")
    return "\n".join(lines)


def render_json(findings: list[Finding], *, context: dict | None = None,
                coverage: dict[str, str] | None = None) -> str:
    counts = Counter(x.severity for x in findings)
    coverage = coverage if coverage is not None else {}
    complete = not counts[Severity.SKIPPED] and all(
        value == "completed" for value in coverage.values()
    )
    code = exit_code(findings)
    return json.dumps({
        "version": JSON_VERSION,
        "context": context or {},
        "status": _STATUS[code if code or complete else 4],
        "assessment_complete": complete,
        "checks": coverage,
        "summary": {
            "checks_total": len(coverage),
            "checks_completed": sum(value == "completed" for value in coverage.values()),
            "checks_partial": sum(value == "partial" for value in coverage.values()),
            "checks_skipped": sum(value == "skipped" for value in coverage.values()),
            "critical": counts[Severity.CRITICAL],
            "warning": counts[Severity.WARNING],
            "info": counts[Severity.INFO],
            "skipped": counts[Severity.SKIPPED],
        },
        "findings": [asdict(x) for x in sort_findings(findings)],
    }, indent=2, allow_nan=False)
