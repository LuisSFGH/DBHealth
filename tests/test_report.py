import json

from dbhealth.core.findings import Finding, Severity
from dbhealth.core.report import render_json, render_text


def finding(severity, check, message="message", next_step=""):
    return Finding("postgres", check, severity, "orders", message, {"size": 1}, next_step)


warning = finding(Severity.WARNING, "indexes", next_step="Check the replicas too.")
critical = finding(Severity.CRITICAL, "replication")


def test_text_is_sorted_and_aligned():
    lines = [x for x in render_text([warning, critical]).splitlines() if not x.startswith(" ")]
    assert lines[0].startswith("CRITICAL  replication  ")
    assert lines[1].startswith("WARNING   indexes      ")


def test_next_step_is_indented_below_only_when_present():
    lines = render_text([critical, warning]).splitlines()
    assert len(lines) == 3
    assert lines[2].startswith(" ") and lines[2].strip() == "Check the replicas too."


def test_text_when_nothing_found():
    assert render_text([]) == "No problems found."


def test_text_when_only_info_or_skipped():
    text = render_text([finding(Severity.SKIPPED, "queries"), finding(Severity.INFO, "bloat")])
    assert "Assessment incomplete" in text
    assert "No problems found" not in text
    assert "No problems found" not in render_text([warning])


def test_json_shape():
    d = json.loads(render_json([warning]))
    assert d["version"] == 2
    assert set(d["findings"][0]) == {
        "engine", "check", "severity", "object", "message", "values", "next_step"
    }


def test_json_is_sorted():
    d = json.loads(render_json([warning, critical]))
    assert [x["severity"] for x in d["findings"]] == ["CRITICAL", "WARNING"]
