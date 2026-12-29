import psycopg
import pytest

from dbhealth.cli import CHECKS
from dbhealth.core.thresholds import Thresholds
from dbhealth.engines.postgres.connection import (
    UnsupportedServer,
    connect,
    require_supported_version,
)
from dbhealth.engines.postgres.runner import run_checks


def show(conn, setting):
    return conn.execute(f"show {setting}").fetchone()[setting]


def test_session_refuses_writes(primary_dsn):
    with connect(primary_dsn) as c, c.read_only_transaction(), pytest.raises(psycopg.errors.ReadOnlySqlTransaction):
        c.execute("create table nope (i int)")


def test_timeouts_are_set(primary_dsn):
    with connect(primary_dsn) as c, c.read_only_transaction():
        assert show(c, "statement_timeout") == "10s"
        assert show(c, "lock_timeout") == "1s"


def test_statement_timeout_can_be_changed(primary_dsn):
    with connect(primary_dsn, timeout_seconds=3) as c, c.read_only_transaction():
        assert show(c, "statement_timeout") == "3s"


def test_dsn_options_survive_but_cannot_allow_writes(primary_dsn):
    options = "-c work_mem=7MB -c default_transaction_read_only=off"
    with connect(f"{primary_dsn} options='{options}'") as c, c.read_only_transaction():
        assert show(c, "work_mem") == "7MB"
        assert show(c, "transaction_read_only") == "on"


def test_versions_below_14_are_refused():
    require_supported_version(140000)
    with pytest.raises(UnsupportedServer, match="13.9"):
        require_supported_version(130009)


def test_connects_to_a_standby(standby_dsn):
    with connect(standby_dsn) as c, c.read_only_transaction():
        assert c.execute("select pg_is_in_recovery() as standby").fetchone()["standby"]


def test_explicit_connection_lock_timeout_and_catalog_path(primary_dsn):
    dsn = primary_dsn + " options='-c search_path=public'"
    with connect(dsn, connect_timeout_seconds=6, lock_timeout_seconds=2) as conn, conn.read_only_transaction():
        assert show(conn, "lock_timeout") == "2s"
        assert show(conn, "search_path") == "pg_catalog, pg_temp"
        assert conn.info.get_parameters()["connect_timeout"] == "6"


SESSION = ["default_transaction_read_only", "search_path", "statement_timeout", "lock_timeout"]


def test_checks_leave_nothing_behind_on_the_server_connection(primary_dsn):
    """A pooler in transaction mode gives the same server connection to other applications."""
    with psycopg.connect(primary_dsn, autocommit=True) as plain:
        before = [plain.execute(f"show {name}").fetchone()[0] for name in SESSION]
    with connect(primary_dsn) as c:
        coverage = {}
        run_checks(c, Thresholds(), CHECKS, coverage=coverage)
        assert set(coverage) == set(CHECKS)
        assert [show(c, name) for name in SESSION] == before
        assert c.execute("select count(*) as n from pg_prepared_statements").fetchone()["n"] == 0


def test_every_check_runs_read_only_with_the_limits(primary_dsn):
    seen = []

    def look(conn, thresholds):
        seen.append([show(conn, name) for name in
                     ["transaction_read_only", "search_path", "statement_timeout", "lock_timeout"]])
        return []

    with connect(primary_dsn, timeout_seconds=3, lock_timeout_seconds=2) as c:
        run_checks(c, Thresholds(), {"first": look, "second": look})
    assert seen == [["on", "pg_catalog, pg_temp", "3s", "2s"]] * 2
