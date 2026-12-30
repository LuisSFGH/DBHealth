import threading
import time

import psycopg
import pytest

from dbhealth.core.findings import Severity
from dbhealth.core.thresholds import Thresholds
from dbhealth.engines.postgres.connection import connect
from dbhealth.engines.postgres.indexes import check, evaluate, severity_for
from dbhealth.engines.postgres.runner import CheckSkipped

WARNING, INFO = Severity.WARNING, Severity.INFO


@pytest.fixture
def orders(admin):
    """A table with one index of every kind that matters here."""
    admin.execute("""
        create table orders (
            id int primary key,
            code int unique,
            period int4range,
            customer int,
            exclude using gist (period with &&)
        )""")
    admin.execute("create index orders_old_idx on orders (customer)")
    admin.execute("insert into orders select i, i, int4range(i, i + 1), i"
                  " from generate_series(1, 2000) i")


def check_as(dsn, **thresholds):
    with connect(dsn) as conn, conn.read_only_transaction():
        return check(conn, Thresholds(**thresholds))


@pytest.mark.parametrize("days,expected", [(41, INFO), (30, INFO), (29, INFO), (None, INFO)])
def test_severity(days, expected):
    assert severity_for(days, 30) == expected


@pytest.mark.parametrize("days,text", [
    (41.7, "database statistics age 41 days"),
    (1.2, "database statistics age 1 day"),
    (0.3, "database statistics age less than a day"),
    (None, "database statistics start unknown"),
])
def test_message_says_how_long_statistics_were_collected(days, text):
    row = {"index": "s.i", "table": "s.t", "size_bytes": 2254857830, "database_stats_days": days}
    found = evaluate(row, Thresholds())
    assert text in found.message and "2.1 GB" in found.message


def test_only_plain_unused_index_is_reported(orders, schema, monitor_dsn):
    found = check_as(monitor_dsn, index_min_mb=0)
    assert [x.object for x in found] == [f"{schema}.orders_old_idx"]
    assert (found[0].engine, found[0].check) == ("postgres", "indexes")
    assert "replica" in found[0].next_step
    # The history can be longer than the life of the index, which PostgreSQL does not record.
    assert "new or individually reset" in found[0].next_step


def test_invalid_index_is_not_reported(admin, orders, monitor_dsn):
    admin.execute("""update pg_index set indisvalid = false
                     where indexrelid = 'orders_old_idx'::regclass""")
    assert check_as(monitor_dsn, index_min_mb=0) == []


def test_small_index_is_not_reported(orders, monitor_dsn):
    assert check_as(monitor_dsn, index_min_mb=1) == []


def test_used_index_is_not_reported(admin, orders, schema, primary_dsn, monitor_dsn):
    with psycopg.connect(primary_dsn) as conn:
        conn.execute("set enable_seqscan = off")
        conn.execute(f"select count(*) from {schema}.orders where customer = 7")
    # The server publishes the scan shortly after that session ends.
    deadline = time.monotonic() + 10
    while check_as(monitor_dsn, index_min_mb=0) and time.monotonic() < deadline:
        time.sleep(0.1)
    assert check_as(monitor_dsn, index_min_mb=0) == []


def test_names_are_quoted_when_needed(admin, orders, schema, monitor_dsn):
    admin.execute('alter index orders_old_idx rename to "Old Index"')
    [found] = check_as(monitor_dsn, index_min_mb=0)
    assert found.object == f'{schema}."Old Index"'


def test_skipped_when_scans_are_not_counted(primary_dsn):
    with pytest.raises(CheckSkipped) as exc:
        check_as(f"{primary_dsn} options='-c track_counts=off'")
    assert "track_counts" in exc.value.reason


@pytest.fixture
def two_indexes(admin, schema):
    admin.execute("create table orders (a int, b int)")
    admin.execute("insert into orders select i, i from generate_series(1, 20000) i")
    admin.execute("create index locked_idx on orders (a)")
    admin.execute("create index free_idx on orders (b)")
    return {f"{schema}.locked_idx", f"{schema}.free_idx"}


def assert_both_found(dsn, names):
    found = check_as(dsn, index_min_mb=0.1)
    assert {x.object for x in found} == names
    assert all(x.values["size_bytes"] > 100_000 for x in found)


def test_a_locked_index_does_not_hide_the_others(two_indexes, schema, primary_dsn, monitor_dsn):
    with psycopg.connect(primary_dsn) as other:
        other.execute(f"drop index {schema}.locked_idx")
        try:
            assert_both_found(monitor_dsn, two_indexes)
        finally:
            other.rollback()


def test_a_lock_still_waited_for_does_not_hide_the_others(
    two_indexes, admin, schema, primary_dsn, monitor_dsn
):
    """A session that queues for the lock makes everyone after it wait too."""

    def reindex():
        with psycopg.connect(primary_dsn) as other:
            other.execute(f"reindex index {schema}.locked_idx")
            other.rollback()

    waiting = threading.Thread(target=reindex, daemon=True)
    with psycopg.connect(primary_dsn) as reader:
        reader.execute(f"select from {schema}.orders where a = 1")
        waiting.start()
        try:
            deadline = time.monotonic() + 10
            while not admin.execute("select 1 from pg_locks where not granted").fetchone():
                assert time.monotonic() < deadline
                time.sleep(0.05)
            assert_both_found(monitor_dsn, two_indexes)
        finally:
            reader.rollback()
            waiting.join(timeout=10)


@pytest.mark.parametrize("days,early", [(3.0, True), (29.9, True), (30.0, False), (90.0, False), (None, False)])
def test_says_when_the_statistics_are_younger_than_wanted(days, early):
    row = {"index": "s.i", "table": "s.t", "size_bytes": 20_000_000, "database_stats_days": days}
    found = evaluate(row, Thresholds(index_min_stats_days=30))
    assert ("too early to judge" in found.message) is early
    assert ("30 days" in found.next_step) is early
    assert found.severity == INFO
