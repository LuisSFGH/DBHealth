import time

import pytest

from dbhealth.core.findings import Severity
from dbhealth.core.thresholds import Thresholds
from dbhealth.core.units import MB
from dbhealth.engines.postgres import bloat
from dbhealth.engines.postgres.bloat import check, check_exact, severity_for
from dbhealth.engines.postgres.connection import connect
from dbhealth.engines.postgres.runner import CheckSkipped

CRITICAL, WARNING, INFO = Severity.CRITICAL, Severity.WARNING, Severity.INFO
SKIPPED = Severity.SKIPPED
SMALL = Thresholds(bloat_warning_mb=1, bloat_critical_mb=1)


def create(admin, table, rows=20_000, options=""):
    admin.execute(f"create table {table} (id int, note text)"
                  f" with (autovacuum_enabled = off{options})")
    admin.execute(f"insert into {table} select i, repeat('x', 200)"
                  f" from generate_series(1, {rows}) i")


def create_bloated(admin, table, rows=20_000):
    create(admin, table, rows)
    admin.execute(f"delete from {table} where id % 2 = 0")
    admin.execute(f"vacuum analyze {table}")


def check_as(dsn, thresholds=SMALL):
    with connect(dsn) as conn, conn.read_only_transaction():
        return check(conn, thresholds)


@pytest.mark.parametrize("pct,mb,expected", [
    (31, 101, WARNING), (31, 99, None), (30, 500, None), (61, 1025, CRITICAL), (61, 500, WARNING)])
def test_severity(pct, mb, expected):
    assert severity_for(pct, mb * MB, Thresholds()) == expected


def test_estimate_finds_bloat(admin, schema, primary_dsn):
    create_bloated(admin, "orders", rows=200_000)
    create(admin, "clean")
    admin.execute("analyze clean")
    found = check_as(primary_dsn)
    assert [x.object for x in found] == [f"{schema}.orders"]
    assert (found[0].engine, found[0].check) == ("postgres", "bloat")
    assert 45 <= found[0].values["bloat_pct"] <= 55
    assert "estimated" in found[0].message


def test_reserved_space_is_not_bloat(admin, primary_dsn):
    create(admin, "orders", options=", fillfactor = 50")
    admin.execute("analyze orders")
    assert check_as(primary_dsn) == []


def test_bloat_in_a_parent_table_is_found(admin, schema, primary_dsn):
    create_bloated(admin, "orders")
    admin.execute("create table archive () inherits (orders)")
    admin.execute("insert into archive select * from orders limit 10")
    admin.execute("analyze orders")
    admin.execute("analyze archive")
    assert [x.object for x in check_as(primary_dsn)] == [f"{schema}.orders"]


def test_skipped_without_read_access(admin, monitor_dsn):
    create_bloated(admin, "orders")
    with pytest.raises(CheckSkipped) as exc:
        check_as(monitor_dsn)
    assert "pg_read_all_data" in exc.value.next_step


def test_unreadable_tables_are_counted(admin, schema, monitor_dsn):
    create_bloated(admin, "orders")
    create_bloated(admin, "secret")
    admin.execute("grant select on orders to monitor")
    bloated, hidden = check_as(monitor_dsn)
    assert bloated.object == f"{schema}.orders"
    assert hidden.severity == SKIPPED and hidden.values["tables"] == 1
    assert "pg_read_all_data" in hidden.next_step


def test_never_analyzed_tables_are_one_info(admin, primary_dsn, monitor_dsn):
    create(admin, "first")
    create(admin, "second")
    for dsn in (primary_dsn, monitor_dsn):
        [found] = check_as(dsn)
        assert found.severity == SKIPPED and found.values["tables"] == 2
        assert "ANALYZE" in found.next_step


def test_old_statistics_of_a_truncated_table_are_not_used(admin, primary_dsn):
    create_bloated(admin, "orders")
    admin.execute("truncate orders")
    admin.execute("insert into orders select i, 'x' from generate_series(1, 20000) i")
    [found] = check_as(primary_dsn)
    assert found.severity == SKIPPED and found.values["tables"] == 1


def test_database_with_nothing_to_report(admin, primary_dsn):
    assert check_as(primary_dsn) == []
    admin.execute("create table empty (i int)")
    admin.execute("vacuum analyze empty")
    assert check_as(primary_dsn) == []


def exact_as(dsn, table, thresholds=SMALL):
    with connect(dsn) as conn, conn.read_only_transaction():
        return check_exact(conn, thresholds, table)


def test_exact_with_monitor_role_and_quoted_name(admin, schema, monitor_dsn):
    create_bloated(admin, '"Order Items"')
    name = f'{schema}."Order Items"'
    [found] = exact_as(monitor_dsn, name)
    assert (found.object, found.severity) == (name, WARNING)
    assert 45 <= found.values["bloat_pct"] <= 55
    assert "measured" in found.message


def test_exact_reports_a_clean_table_too(admin, schema, monitor_dsn):
    create(admin, "clean")
    [found] = exact_as(monitor_dsn, f"{schema}.clean")
    assert found.severity == INFO and found.values["bloat_pct"] < 5


@pytest.mark.parametrize("name", ["nope", "nope.nope", "a b", '"open', "a.b.c.d", "", "work.parts"])
def test_exact_unknown_table_is_skipped(admin, monitor_dsn, name):
    admin.execute("create table parts (i int) partition by range (i)")
    with pytest.raises(CheckSkipped) as exc:
        exact_as(monitor_dsn, name)
    assert "table" in exc.value.reason and name in exc.value.reason


def test_exact_skipped_without_extension(bare_dsn):
    with pytest.raises(CheckSkipped) as exc:
        exact_as(bare_dsn, "public.orders")
    assert exc.value.reason == "pgstattuple not installed"


def test_exact_excludes_intentional_fillfactor_reserve(admin, schema, monitor_dsn):
    create(admin, "reserved", options=", fillfactor = 50")
    [finding] = exact_as(monitor_dsn, f"{schema}.reserved")
    assert finding.values["fillfactor"] == 50
    assert finding.values["free_pct"] > 30
    assert finding.values["bloat_pct"] < 10
    assert finding.severity == INFO
    assert finding.values["method"] == "pgstattuple_adjusted"


def test_partial_column_access_does_not_create_bloat_estimate(admin, monitor_dsn):
    create_bloated(admin, "partial_access")
    admin.execute("grant select (id) on partial_access to monitor")
    with pytest.raises(CheckSkipped):
        check_as(monitor_dsn)


@pytest.mark.parametrize("columns,values", [
    ("a bool, b bigint, c bool, d bigint, e bool, f bigint, g bool, h bigint",
     "true, i, true, i, true, i, true, i"),
    ("id bigint, active bool, created timestamptz, qty smallint, customer bigint, flag bool,"
     " updated timestamptz", "i, true, now(), 1, i, false, now()"),
    ("a bool, b bigint, c bool, d bigint",
     "true, case when i % 2 = 0 then i end, true, i"),
    ("name text, a bigint, code text, b bigint",
     "repeat('x', i % 40), i, repeat('y', i % 9), i"),
    ("a bool, body text, b bigint", "true, repeat('x', 150 + i % 50), i"),
    ("id int, body text", "i, repeat('x', 1700)"),
])
def test_estimate_agrees_with_measurement_on_a_fresh_table(admin, schema, primary_dsn, columns, values):
    admin.execute(f"create table fresh ({columns}) with (autovacuum_enabled = off)")
    admin.execute(f"insert into fresh select {values} from generate_series(1, 100000) i")
    admin.execute("analyze fresh")
    everything = Thresholds(bloat_warning_pct=0, bloat_warning_mb=0)
    estimated = [x.values["bloat_pct"] for x in check_as(primary_dsn, everything)]
    [measured] = exact_as(primary_dsn, f"{schema}.fresh")
    assert max(estimated, default=0) == pytest.approx(measured.values["bloat_pct"], abs=4)


def create_large_rows(admin, table):
    """Rows of 4,200 bytes that stay in the table, so that a page holds one."""
    admin.execute(f"create table {table} (id int, body text) with (autovacuum_enabled = off)")
    admin.execute(f"alter table {table} alter body set storage plain")
    admin.execute(f"insert into {table} select i, repeat('x', 4200) from generate_series(1, 1000) i")
    admin.execute(f"analyze {table}")


def test_rows_that_fill_a_page_alone_are_not_bloat(admin, schema, primary_dsn):
    create_large_rows(admin, "vectors")
    assert check_as(primary_dsn) == []
    [found] = exact_as(primary_dsn, f"{schema}.vectors")
    assert found.severity == INFO and found.values["bloat_pct"] < 5


def test_deleted_large_rows_are_bloat(admin, schema, primary_dsn):
    create_large_rows(admin, "vectors")
    admin.execute("delete from vectors where id % 2 = 0")
    admin.execute("vacuum analyze vectors")
    [estimated] = check_as(primary_dsn)
    [measured] = exact_as(primary_dsn, f"{schema}.vectors")
    assert estimated.values["bloat_pct"] == pytest.approx(50, abs=3)
    assert measured.values["bloat_pct"] == pytest.approx(50, abs=3)


def create_toasted(admin, table, size=8000, rows=2000):
    admin.execute(f"create table {table} (id int, body text)"
                  " with (autovacuum_enabled = off, toast.autovacuum_enabled = off)")
    admin.execute(f"alter table {table} alter body set storage external")
    admin.execute(f"insert into {table} select i, repeat('x', {size}) from generate_series(1, {rows}) i")


@pytest.mark.parametrize("login", ["primary_dsn", "monitor_dsn"])
def test_bloat_in_toast_is_found(admin, schema, request, login):
    create_toasted(admin, "documents")
    admin.execute("delete from documents where id % 10 <> 0")
    admin.execute("vacuum analyze documents")
    found = [x for x in check_as(request.getfixturevalue(login)) if x.severity != SKIPPED]
    [toast] = found
    assert toast.object == f"{schema}.documents" and toast.severity == CRITICAL
    assert toast.values["storage"] == "toast" and 80 <= toast.values["bloat_pct"] <= 91
    assert toast.values["size_bytes"] > 15 * MB
    assert "TOAST" in toast.message and "at least" in toast.message


@pytest.mark.parametrize("size", [2100, 3300, 5000, 8000, 20000])
def test_fresh_toast_is_never_called_bloated(admin, schema, primary_dsn, size):
    create_toasted(admin, "documents", size)
    admin.execute("vacuum analyze documents")
    everything = Thresholds(bloat_warning_pct=0, bloat_warning_mb=0)
    assert [x for x in check_as(primary_dsn, everything) if x.values["storage"] == "toast"] == []


def test_exact_measures_toast_too(admin, schema, monitor_dsn):
    create_toasted(admin, "documents")
    admin.execute("delete from documents where id % 10 <> 0")
    admin.execute("vacuum documents")
    main, toast = exact_as(monitor_dsn, f"{schema}.documents")
    assert (main.values["storage"], toast.values["storage"]) == ("main", "toast")
    assert toast.severity == CRITICAL and toast.values["bloat_pct"] == pytest.approx(90, abs=3)
    assert toast.object == main.object and "TOAST" in toast.message


def test_exact_keeps_the_table_when_toast_takes_too_long(admin, schema, primary_dsn, monkeypatch):
    create_toasted(admin, "documents", rows=10)
    measure = bloat._measure

    def slow_for_toast(conn, function, oid):
        if conn.execute("select relkind = 't' as toast from pg_class where oid = %s", (oid,)).fetchone()["toast"]:
            conn.execute("select pg_sleep(3)")
        return measure(conn, function, oid)

    monkeypatch.setattr(bloat, "_measure", slow_for_toast)
    with connect(primary_dsn, timeout_seconds=1) as conn, conn.read_only_transaction():
        main, toast = check_exact(conn, SMALL, f"{schema}.documents")
    assert main.severity == INFO
    assert toast.severity == SKIPPED and "--timeout" in toast.next_step


def test_large_toast_that_was_never_vacuumed_is_not_called_healthy(admin, primary_dsn):
    create_toasted(admin, "documents")
    create_toasted(admin, "small", rows=10)
    admin.execute("analyze documents")
    admin.execute("analyze small")
    deadline = time.monotonic() + 10
    while not (found := check_as(primary_dsn)):  # the counters arrive a little later
        assert time.monotonic() < deadline
        time.sleep(0.1)
        admin.execute("select 1")  # PostgreSQL 14 sends them with a later statement
    [found] = found
    assert found.severity == SKIPPED and found.values["tables"] == 1
    assert "TOAST" in found.message and "VACUUM" in found.next_step


def test_row_security_is_not_blamed_on_missing_statistics(admin, schema, monitor_dsn):
    """PostgreSQL hides the statistics of these tables; ANALYZE does not help."""
    create_bloated(admin, "orders")
    create_bloated(admin, "private")
    admin.execute("alter table private enable row level security")
    admin.execute("grant select on orders, private to monitor")
    bloated, hidden = check_as(monitor_dsn)
    assert bloated.object == f"{schema}.orders"
    assert hidden.severity == SKIPPED and hidden.values["tables"] == 1
    assert "row-level security" in hidden.message
    assert "ANALYZE" not in hidden.next_step and "--exact" in hidden.next_step
    assert exact_as(monitor_dsn, f"{schema}.private")[0].severity == WARNING


def test_row_security_that_does_not_apply_to_the_login_changes_nothing(admin, schema, primary_dsn):
    create_bloated(admin, "private")
    admin.execute("alter table private enable row level security")
    assert [x.object for x in check_as(primary_dsn)] == [f"{schema}.private"]
