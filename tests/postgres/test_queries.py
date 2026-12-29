import pytest

from dbhealth.core.findings import Severity
from dbhealth.core.thresholds import Thresholds
from dbhealth.engines.postgres.connection import connect
from dbhealth.engines.postgres.queries import check, readable
from dbhealth.engines.postgres.runner import CheckSkipped

SLEEP = "select pg_sleep(0.06)"


@pytest.fixture
def run_slowly(admin):
    """Run a statement three times, with statistics starting from zero."""
    admin.execute("select pg_stat_statements_reset()")

    def run(statement):
        for _ in range(3):
            admin.execute(statement)

    return run


def check_as(dsn, **thresholds):
    with connect(dsn) as conn, conn.read_only_transaction():
        return check(conn, Thresholds(**thresholds), show_query_text=True)


def test_reports_slow_query(run_slowly, monitor_dsn):
    run_slowly(SLEEP)
    [found] = check_as(monitor_dsn, query_warning_ms=50, query_min_calls=3)
    assert (found.engine, found.check) == ("postgres", "queries")
    assert found.severity == Severity.WARNING and "pg_sleep" in found.message
    assert found.values["calls"] == 3 and found.values["mean_ms"] > 50


def test_critical_when_over_the_critical_limit(run_slowly, monitor_dsn):
    run_slowly(SLEEP)
    [found] = check_as(monitor_dsn, query_warning_ms=10, query_critical_ms=50, query_min_calls=3)
    assert found.severity == Severity.CRITICAL


def test_ignores_few_calls(run_slowly, monitor_dsn):
    run_slowly(SLEEP)
    assert check_as(monitor_dsn, query_warning_ms=50, query_min_calls=10) == []


def test_largest_total_time_first_up_to_the_limit(run_slowly, monitor_dsn):
    run_slowly(SLEEP)
    run_slowly("select pg_sleep(0.08), 'longer'")
    found = check_as(monitor_dsn, query_warning_ms=50, query_min_calls=3)
    assert [x.values["calls"] for x in found] == [3, 3]
    assert found[0].values["total_ms"] > found[1].values["total_ms"]
    assert check_as(monitor_dsn, query_warning_ms=50, query_min_calls=3, query_limit=1) == found[:1]


def test_other_databases_are_ignored(run_slowly, bare_dsn, monitor_dsn):
    with connect(bare_dsn) as other:
        for _ in range(3):
            other.execute(SLEEP)
    assert check_as(monitor_dsn, query_warning_ms=50, query_min_calls=3) == []


def test_query_text_is_cut(run_slowly, monitor_dsn):
    run_slowly(SLEEP + ", 1 as filler" * 40)
    [found] = check_as(monitor_dsn, query_warning_ms=50, query_min_calls=3)
    assert len(found.values["query"]) == 200


@pytest.mark.parametrize("text", [
    "alter role app password 's3cret'",
    "ALTER ROLE app ENCRYPTED PASSWORD E's3cret' VALID UNTIL 'tomorrow'",
    "alter role app password $$s3cret$$",
    "create subscription s connection 'host=db password=s3cret' publication p",
])
def test_passwords_in_statements_are_hidden(text):
    assert "s3cret" not in readable(text)


def test_ordinary_statements_stay_readable():
    text = "select id\n  from users where password = $1 and active"
    assert readable(text) == "select id from users where password = $1 and active"


def test_skipped_without_extension(bare_dsn):
    with pytest.raises(CheckSkipped) as exc:
        check_as(bare_dsn)
    assert exc.value.reason == "pg_stat_statements not installed"
    assert "CREATE EXTENSION" in exc.value.next_step


def test_skipped_when_not_preloaded(not_preloaded_dsn):
    with pytest.raises(CheckSkipped) as exc:
        check_as(not_preloaded_dsn)
    assert exc.value.reason == "pg_stat_statements not preloaded"
    assert "shared_preload_libraries" in exc.value.next_step
    assert "restart" in exc.value.next_step


def test_extension_in_another_schema(admin, run_slowly, monitor_dsn):
    admin.execute("create schema extensions")
    admin.execute("grant usage on schema extensions to monitor")
    admin.execute("alter extension pg_stat_statements set schema extensions")
    try:
        for _ in range(3):
            admin.execute(SLEEP)
        assert len(check_as(monitor_dsn, query_warning_ms=50, query_min_calls=3)) == 1
    finally:
        admin.execute("alter extension pg_stat_statements set schema public")
        admin.execute("drop schema extensions")


def test_default_query_report_excludes_sql(run_slowly, monitor_dsn):
    run_slowly(SLEEP)
    with connect(monitor_dsn) as conn, conn.read_only_transaction():
        [finding] = check(conn, Thresholds(query_warning_ms=50, query_min_calls=3))
    assert "pg_sleep" not in finding.message
    assert "query" not in finding.values
    assert finding.object


def test_limit_prefers_critical_over_total_runtime(run_slowly, monitor_dsn):
    for _ in range(5):
        run_slowly("select pg_sleep(0.04)")
    run_slowly("select pg_sleep(0.15), 'critical'")
    [finding] = check_as(monitor_dsn, query_warning_ms=20, query_critical_ms=100,
                         query_min_calls=3, query_limit=1)
    assert finding.severity == Severity.CRITICAL
