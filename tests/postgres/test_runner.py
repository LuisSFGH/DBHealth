from dbhealth.core.findings import Finding, Severity
from dbhealth.core.thresholds import Thresholds
from dbhealth.engines.postgres.connection import connect
from dbhealth.engines.postgres.runner import CheckSkipped, run_checks


def slow(conn, thresholds):
    conn.execute("select pg_sleep(3)")
    return []


def ok(conn, thresholds):
    conn.execute("select 1")
    return [Finding("postgres", "ok", Severity.INFO, "", "fine", {}, "")]


def missing(conn, thresholds):
    raise CheckSkipped("missing", "install it")


def test_one_failure_does_not_stop_the_rest(primary_dsn):
    with connect(primary_dsn, timeout_seconds=1) as c:
        result = run_checks(c, Thresholds(), {"slow": slow, "ok": ok})
    assert [(x.check, x.severity) for x in result] == [
        ("slow", Severity.SKIPPED),
        ("ok", Severity.INFO),
    ]
    assert "statement timeout" in result[0].message
    assert "--timeout" in result[0].next_step


def test_check_skipped_keeps_its_reason(primary_dsn):
    with connect(primary_dsn) as c:
        [x] = run_checks(c, Thresholds(), {"queries": missing})
    assert (x.engine, x.check, x.severity) == ("postgres", "queries", Severity.SKIPPED)
    assert (x.message, x.next_step) == ("missing", "install it")


def test_coverage_includes_successful_checks_without_findings(primary_dsn):
    coverage = {}
    with connect(primary_dsn) as c:
        result = run_checks(c, Thresholds(), {
            "empty": lambda conn, thresholds: [],
            "missing": missing,
        }, coverage=coverage)
    assert coverage == {"empty": "completed", "missing": "skipped"}
    assert result[0].severity == Severity.SKIPPED
