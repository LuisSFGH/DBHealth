from dbhealth.core.findings import Finding, Severity, exit_code, sort_findings

CRITICAL, WARNING, INFO, SKIPPED = Severity


def f(severity, object="orders"):
    return Finding("postgres", "bloat", severity, object, "message", {}, "")


def test_exit_codes():
    assert exit_code([]) == 0
    assert exit_code([f(INFO), f(SKIPPED)]) == 4
    assert exit_code([f(SKIPPED), f(WARNING)]) == 1
    assert exit_code([f(SKIPPED), f(CRITICAL)]) == 2
    assert exit_code([f(INFO), f(WARNING)]) == 1
    assert exit_code([f(WARNING), f(CRITICAL)]) == 2


def test_severity_values_equal_names():
    assert [s.value for s in Severity] == ["CRITICAL", "WARNING", "INFO", "SKIPPED"]


def test_sort_is_by_severity_and_stable():
    findings = [f(SKIPPED), f(WARNING, "b"), f(INFO), f(WARNING, "a"), f(CRITICAL)]
    result = [(x.severity, x.object) for x in sort_findings(findings)]
    assert result == [
        (CRITICAL, "orders"),
        (WARNING, "b"),
        (WARNING, "a"),
        (INFO, "orders"),
        (SKIPPED, "orders"),
    ]
