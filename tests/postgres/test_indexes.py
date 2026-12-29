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
