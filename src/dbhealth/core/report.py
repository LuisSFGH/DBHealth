"""Turn findings into text for people or JSON for other tools."""

import json
from dataclasses import asdict

from dbhealth.core.findings import Finding, exit_code, sort_findings

JSON_VERSION = 1
_SEVERITY_WIDTH = 8  # len("CRITICAL")
_CHECK_WIDTH = 11  # len("replication")


def render_text(findings: list[Finding]) -> str:
    if not findings:
        return "No problems found."
    lines = []
    for finding in sort_findings(findings):
        severity = finding.severity.value.ljust(_SEVERITY_WIDTH)
        check = finding.check.ljust(_CHECK_WIDTH)
        lines.append(f"{severity}  {check}  {finding.message}")
        if finding.next_step:
            lines.append(" " * (_SEVERITY_WIDTH + 2) + finding.next_step)
    if exit_code(findings) == 0:
        lines.append("No problems found in the checks that ran.")
    return "\n".join(lines)


def render_json(findings: list[Finding]) -> str:
    return json.dumps(
        {"version": JSON_VERSION, "findings": [asdict(x) for x in sort_findings(findings)]},
        indent=2,
    )
