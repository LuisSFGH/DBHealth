import re
from datetime import datetime, timezone

import psycopg
import pytest
from psycopg.conninfo import make_conninfo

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


def test_says_since_when_the_calls_were_counted(run_slowly, monitor_dsn):
    before = datetime.now(timezone.utc)
    run_slowly("select pg_stat_statements_reset()")
    run_slowly(SLEEP)
    [found] = check_as(monitor_dsn, query_warning_ms=50, query_min_calls=3)
    since = datetime.fromisoformat(found.values["stats_since"])
    assert before <= since <= datetime.now(timezone.utc)
    assert since.utcoffset().total_seconds() == 0
    assert f"over 3 calls since {since:%Y-%m-%d}" in found.message


def test_the_suggested_reset_clears_only_that_query(admin, run_slowly, monitor_dsn):
    """A query that was fixed must not be reported for ever."""
    admin.execute('create schema "Ext"')
    admin.execute('grant usage on schema "Ext" to monitor')
    admin.execute('alter extension pg_stat_statements set schema "Ext"')
    try:
        for statement in (SLEEP, "select pg_sleep(0.08), 'other'"):
            for _ in range(3):
                admin.execute(statement)
        other, fixed = check_as(monitor_dsn, query_warning_ms=50, query_min_calls=3)
        [command] = re.findall(r"SELECT .*;", fixed.next_step)
        admin.execute(command)
        left = check_as(monitor_dsn, query_warning_ms=50, query_min_calls=3)
        assert [x.object for x in left] == [other.object]
    finally:
        admin.execute("alter extension pg_stat_statements set schema public")
        admin.execute('drop schema "Ext"')


def test_no_reset_is_suggested_when_the_query_id_is_hidden(run_slowly, primary_dsn, monitor_dsn):
    run_slowly(SLEEP)
    with psycopg.connect(primary_dsn, autocommit=True) as conn:
        conn.execute("revoke pg_monitor from monitor")
        try:
            [found] = check_as(monitor_dsn, query_warning_ms=50, query_min_calls=3)
        finally:
            conn.execute("grant pg_monitor to monitor")
    assert found.object == "" and "reset" not in found.next_step


@pytest.mark.parametrize("text", [
    r"create server s options (path 'C:\data\', token 's3cret')",
    r"create server s options (path 'it\'s', token 's3cret')",  # standard_conforming_strings = off
    r"create server s options (path E'it\'s', token 's3cret')",
    r"select date'C:\', 's3cret'",
    """comment on table "it's" is 's3cret'""",
    "select 1 /* a /* b */ s3cret */",
    "select 1 /* s3cret",
    "select 's3cret",
    "do $\u00e9tag$ s3cret $\u00e9tag$",
    "do $a$ s3cret",
])
def test_quoted_values_and_comments_are_hidden(text):
    shown = readable(text)
    assert "s3cret" not in shown and "***" in shown


@pytest.mark.parametrize("text,shown", [
    ("""select "it's", "a--b" from t where id = $1""", """select "it's", "a--b" from t where id = $1"""),
    (r"copy t from 'C:\data\file' with (header)", "copy t from *** with (header)"),
    ("select 'it''s' /* note */ from t", "select *** *** from t"),
])
def test_the_rest_of_the_statement_stays(text, shown):
    assert readable(text) == shown


def test_skipped_when_the_extension_was_not_updated(bare_dsn):
    """pg_upgrade keeps the old version until someone updates it."""
    dsn = make_conninfo(bare_dsn, dbname="old_extension")
    with psycopg.connect(bare_dsn, autocommit=True) as conn:
        conn.execute("create database old_extension")
    with psycopg.connect(dsn, autocommit=True) as conn:
        conn.execute("create extension pg_stat_statements version '1.8'")
        with pytest.raises(CheckSkipped) as exc:
            check_as(dsn)
        assert "1.8" in exc.value.reason
        [command] = re.findall(r"ALTER EXTENSION \w+ UPDATE", exc.value.next_step)
        conn.execute(command)
        check_as(dsn)


def test_unreadable_text_in_another_database_does_not_stop_the_check(
    run_slowly, bare_dsn, monitor_dsn
):
    """The extension keeps the statements of all databases together."""
    with psycopg.connect(bare_dsn, autocommit=True) as conn:
        conn.execute("create database other_encoding encoding 'SQL_ASCII' locale 'C'"
                     " template template0")
    other = make_conninfo(bare_dsn, dbname="other_encoding")
    with psycopg.connect(other, autocommit=True) as conn:
        conn.execute(b'select 1 as "caf\xe9"')
    run_slowly(SLEEP)
    with connect(monitor_dsn) as conn, conn.read_only_transaction():
        [found] = check(conn, Thresholds(query_warning_ms=50, query_min_calls=3))
    assert found.values["calls"] == 3
