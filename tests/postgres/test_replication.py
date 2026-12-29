import time

import psycopg
import pytest

from dbhealth.core.findings import Severity
from dbhealth.core.thresholds import Thresholds
from dbhealth.core.units import MB
from dbhealth.engines.postgres.connection import connect
from dbhealth.engines.postgres.replication import (
    check,
    evaluate_primary,
    evaluate_standby,
    severity_for,
)
from dbhealth.engines.postgres.runner import CheckSkipped

CRITICAL, WARNING, INFO = Severity.CRITICAL, Severity.WARNING, Severity.INFO
PENDING = "pg_wal_lsn_diff(pg_last_wal_receive_lsn(), pg_last_wal_replay_lsn())"


def wait_until(conn, condition):
    deadline = time.monotonic() + 20
    while not conn.execute(f"select {condition}").fetchone()[0]:
        assert time.monotonic() < deadline, f"never became true: {condition}"
        time.sleep(0.05)


def resume(standby):
    standby.execute("select pg_wal_replay_resume()")
    wait_until(standby, f"{PENDING} <= 0")


@pytest.fixture
def standby(standby_dsn):
    """A superuser connection to the standby; replay always runs again afterwards."""
    with psycopg.connect(standby_dsn, autocommit=True) as conn:
        try:
            yield conn
        finally:
            resume(conn)


@pytest.fixture
def paused(admin, standby):
    """Replay is paused while over 5 MB wait on the standby."""
    standby.execute("select pg_wal_replay_pause()")
    wait_until(standby, "pg_get_wal_replay_pause_state() = 'paused'")
    admin.execute("create table filler as"
                  " select i, repeat('x', 200) from generate_series(1, 30000) i")
    wait_until(standby, f"{PENDING} > 5 * 1024 * 1024")
    return standby


def check_as(dsn, **thresholds):
    with connect(dsn) as conn, conn.read_only_transaction():
        return check(conn, Thresholds(**thresholds))


@pytest.mark.parametrize("seconds,mb,expected", [
    (31, 0, WARNING), (0.2, 101, WARNING), (301, 0, CRITICAL), (0.2, 1025, CRITICAL),
    (30, 100, None), (None, 0, None), (None, None, None)])
def test_severity(seconds, mb, expected):
    assert severity_for(seconds, mb and mb * MB, Thresholds()) == expected


def test_paused_replica_seen_from_primary(paused, monitor_dsn):
    [found] = check_as(monitor_dsn, lag_warning_mb=1)
    assert (found.engine, found.check, found.object) == ("postgres", "replication", "replica1")
    assert found.severity == WARNING and found.values["lag_bytes"] > 1024 * 1024
    assert "MB" in found.message and found.next_step


def test_paused_replica_seen_from_standby(paused, standby_dsn):
    time.sleep(2)
    [found] = check_as(standby_dsn, lag_warning_mb=1)
    assert found.severity == WARNING and found.values["lag_bytes"] > MB
    assert found.values["lag_seconds"] is None
    assert found.object == "this standby"


def test_idle_standby_is_caught_up(paused, standby_dsn):
    resume(paused)
    time.sleep(2)
    [found] = check_as(standby_dsn, lag_warning_seconds=1)
    assert found.severity == INFO and "caught up" in found.message


def test_healthy_replica_is_info(standby, monitor_dsn):
    [found] = check_as(monitor_dsn)
    assert (found.object, found.severity) == ("replica1", INFO)


def test_no_replicas_is_info():
    [found] = evaluate_primary([], Thresholds())
    assert found.severity == INFO
    assert "no replicas" in found.message and "topology is unknown" in found.message


def test_replicas_with_the_same_name_can_be_told_apart():
    row = {"name": "walreceiver", "address": "10.0.0.5", "state": "streaming",
           "lag_seconds": 412.0, "lag_bytes": 27 * MB}
    [found] = evaluate_primary([row], Thresholds())
    assert found.object == "walreceiver (10.0.0.5)" and found.severity == CRITICAL
    assert "412 s" in found.message and "27.0 MB" in found.message


def test_standby_without_a_connection_to_a_primary_says_so():
    row = {"lag_seconds": 9000.0, "lag_bytes": 0, "receiving": False}
    [found] = evaluate_standby(row, Thresholds())
    assert found.severity == Severity.SKIPPED and "not receiving" in found.message


def test_skipped_when_the_login_cannot_see_lag(standby, primary_dsn, monitor_dsn):
    with psycopg.connect(primary_dsn, autocommit=True) as conn:
        conn.execute("revoke pg_monitor from monitor")
        try:
            with pytest.raises(CheckSkipped) as exc:
                check_as(monitor_dsn)
        finally:
            conn.execute("grant pg_monitor to monitor")
    assert "pg_monitor" in exc.value.next_step


def test_standby_that_never_streamed_is_not_called_caught_up(archive_standby_dsn):
    [found] = check_as(archive_standby_dsn)
    assert "caught up" not in found.message
    assert found.values["lag_bytes"] is None


def test_standby_restoring_from_archive_is_judged_by_time():
    row = {"lag_seconds": 9000.0, "lag_bytes": None, "receiving": False}
    [found] = evaluate_standby(row, Thresholds())
    assert found.severity == Severity.SKIPPED
    assert found.values["last_replay_age_seconds"] == 9000.0
    assert found.values["lag_seconds"] is None
