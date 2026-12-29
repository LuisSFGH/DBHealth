import re

import psycopg
import pytest

from dbhealth.core.findings import Severity
from dbhealth.core.thresholds import Thresholds
from dbhealth.core.units import MB
from dbhealth.engines.postgres.connection import connect
from dbhealth.engines.postgres.slots import check, evaluate

CRITICAL, WARNING, INFO = Severity.CRITICAL, Severity.WARNING, Severity.INFO


def check_as(dsn, **thresholds):
    with connect(dsn) as conn, conn.read_only_transaction():
        return check(conn, Thresholds(**thresholds))


def drop_slots(dsn):
    with psycopg.connect(dsn, autocommit=True) as conn:
        conn.execute("select pg_drop_replication_slot(slot_name) from pg_replication_slots"
                     " where not active")


@pytest.fixture
def abandoned(admin, primary_dsn):
    """A slot whose replica is gone."""
    admin.execute("select pg_create_physical_replication_slot('gone', true)")
    yield "gone"
    drop_slots(primary_dsn)


def write_wal(admin, table):
    """Over 5 MB."""
    admin.execute(f"create table {table} as"
                  " select i, repeat('x', 200) from generate_series(1, 30000) i")


def slot(**values):
    return {"name": "s", "type": "physical", "database": None, "active": False, "synced": False,
            "wal_status": "reserved", "held_bytes": 0, "safe_bytes": None,
            "drop_command": "SELECT drop;"} | values


def test_nothing_to_report_without_slots(monitor_dsn):
    assert check_as(monitor_dsn) == []


def test_abandoned_slot_is_found(admin, abandoned, monitor_dsn):
    write_wal(admin, "filler")
    [found] = check_as(monitor_dsn, lag_warning_mb=1)
    assert (found.engine, found.check, found.object) == ("postgres", "slots", "gone")
    assert found.severity == WARNING and found.values["held_bytes"] > 5 * MB
    assert found.values["active"] is False and found.values["type"] == "physical"
    assert "not in use" in found.message and "MB" in found.message


def test_critical_over_the_critical_limit(admin, abandoned, monitor_dsn):
    write_wal(admin, "filler")
    [found] = check_as(monitor_dsn, lag_warning_mb=1, lag_critical_mb=2)
    assert found.severity == CRITICAL


def test_unused_slot_under_the_limit_is_info(abandoned, monitor_dsn):
    """It still grows, so it is worth a line."""
    [found] = check_as(monitor_dsn)
    assert found.severity == INFO


def test_the_suggested_command_drops_the_slot(admin, abandoned, monitor_dsn):
    [found] = check_as(monitor_dsn, lag_warning_mb=0)
    [command] = re.findall(r"SELECT .*;", found.next_step)
    admin.execute(command)
    assert check_as(monitor_dsn) == []


def test_slot_that_never_reserved_wal_is_info(admin, primary_dsn, monitor_dsn):
    admin.execute("select pg_create_physical_replication_slot('idle')")
    try:
        [found] = check_as(monitor_dsn, lag_warning_mb=0)
    finally:
        drop_slots(primary_dsn)
    assert found.severity == INFO and found.values["held_bytes"] is None


def test_slot_that_lost_its_wal_is_a_warning(admin, abandoned, monitor_dsn):
    admin.execute("alter system set max_slot_wal_keep_size = '1MB'")
    admin.execute("select pg_reload_conf()")
    try:
        for number in range(4):
            admin.execute(f"create table filler{number} (i int)")
            admin.execute("select pg_switch_wal()")
        admin.execute("checkpoint")
        [found] = check_as(monitor_dsn)
    finally:
        admin.execute("alter system reset max_slot_wal_keep_size")
        admin.execute("select pg_reload_conf()")
    assert found.severity == WARNING and found.values["wal_status"] == "lost"
    assert "rebuilt" in found.next_step


def test_slot_on_a_standby(admin, standby_dsn):
    """A standby has slots of its own, for replicas that follow it."""
    with psycopg.connect(standby_dsn, autocommit=True) as conn:
        conn.execute("select pg_create_physical_replication_slot('cascade', true)")
    try:
        [found] = check_as(standby_dsn)
    finally:
        drop_slots(standby_dsn)
    assert found.object == "cascade" and found.values["held_bytes"] >= 0


def test_slot_in_use_is_reported_only_over_the_limit():
    assert evaluate([slot(active=True, held_bytes=5 * MB)], Thresholds()) == []
    [found] = evaluate([slot(active=True, held_bytes=200 * MB)], Thresholds())
    assert found.severity == WARNING and "in use" in found.message
    assert "SELECT" not in found.next_step


def test_slot_about_to_lose_its_wal_is_a_warning():
    [found] = evaluate([slot(active=True, wal_status="unreserved", held_bytes=MB)], Thresholds())
    assert found.severity == WARNING and "about to lose" in found.message


def test_slot_copied_from_the_primary_is_not_called_abandoned():
    """PostgreSQL 17 keeps failover slots on a standby; they are never active there."""
    assert evaluate([slot(synced=True, held_bytes=5 * MB)], Thresholds()) == []
    [found] = evaluate([slot(synced=True, held_bytes=200 * MB)], Thresholds())
    assert found.severity == WARNING and "SELECT" not in found.next_step
    assert "primary" in found.next_step


def test_logical_slot_names_its_database():
    [found] = evaluate([slot(type="logical", database="app")], Thresholds())
    assert "logical, database app" in found.message and found.values["database"] == "app"
