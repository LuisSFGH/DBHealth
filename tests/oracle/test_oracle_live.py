"""The checks against a real database, with the documented login."""

import json
import time

import pytest
from click.testing import CliRunner
from oracle_helpers import PASSWORD, execute

from dbhealth.cli import main
from dbhealth.core.findings import Severity
from dbhealth.core.thresholds import Thresholds
from dbhealth.core.units import MB

oracledb = pytest.importorskip("oracledb")
from dbhealth.engines.oracle.checks import CHECKS  # noqa: E402
from dbhealth.engines.oracle.connection import connect, read_only_transaction  # noqa: E402
from dbhealth.engines.oracle.runner import run_checks  # noqa: E402

CRITICAL, WARNING, INFO, SKIPPED = (
    Severity.CRITICAL, Severity.WARNING, Severity.INFO, Severity.SKIPPED
)


def run(dsn, user, *names, **thresholds):
    with connect(dsn, user, PASSWORD, timeout_seconds=60) as conn:
        checks = {name: CHECKS[name] for name in names or CHECKS}
        return run_checks(conn, Thresholds(**thresholds), checks)


def test_the_documented_login_can_run_every_check(dsn, monitor):
    assert [x for x in run(dsn, monitor) if x.severity == SKIPPED] == []


def test_missing_grants_are_named_and_enough(admin, dsn, newcomer):
    found = run(dsn, newcomer)
    assert [x.severity for x in found] == [SKIPPED] * len(CHECKS)
    for skipped in found:
        assert "GRANT SELECT ON" in skipped.next_step, skipped
        _, _, commands = skipped.next_step.partition("run: ")
        for command in commands.split(";"):
            if command.strip():
                execute(admin, command)
    assert [x for x in run(dsn, newcomer) if x.severity == SKIPPED] == []


def sql_id(admin, marker):
    [[found]] = execute(admin, "select sql_id from v$sqlstats where sql_text like :m"
                               " and sql_text not like '%v$sqlstats%'", {"m": f"%{marker}%"})
    return found


def test_slow_sql_is_found_but_not_that_of_oracle_itself(admin, app, dsn, monitor):
    for conn, marker in ((app, "app_slow"), (admin, "sys_slow")):
        for _ in range(4):
            execute(conn, f"begin /* {marker} */ dbms_session.sleep(0.2); end;")
    found = run(dsn, monitor, "queries", query_warning_ms=100, query_min_calls=4, query_limit=100)
    names = [x.object for x in found]
    assert sql_id(admin, "app_slow") in names and sql_id(admin, "sys_slow") not in names
    [slow] = [x for x in found if x.object == sql_id(admin, "app_slow")]
    assert slow.severity == WARNING and slow.values["calls"] == 4
    assert 200 <= slow.values["mean_ms"] < 1000


def test_only_indexes_that_nothing_depends_on_are_candidates(app, dsn, monitor):
    execute(app, "create table parent (id number primary key, code number constraint u unique)")
    execute(app, "create table child (id number primary key, a number, b number, c number,"
                 " parent_id number references parent (id))")
    execute(app, "insert into child select level, level, level, level, null"
                 " from dual connect by level <= 20000")
    execute(app, "create index plain_i on child (a)")
    execute(app, "create index supports_fk_i on child (parent_id, b)")
    execute(app, "create index fk_column_too_late_i on child (c, parent_id)")
    execute(app, "create unique index unique_i on child (b)")
    execute(app, "create index function_i on child (a + 1)")
    found = {x.object: x for x in run(dsn, monitor, "indexes", index_min_mb=0)}
    assert set(found) == {"APP.PLAIN_I", "APP.FK_COLUMN_TOO_LATE_I", "APP.FUNCTION_I"}
    plain = found["APP.PLAIN_I"]
    assert plain.severity == INFO and plain.values["table"] == "APP.CHILD"
    assert plain.values["size_bytes"] > 100_000 and "too early to judge" in plain.message


def test_full_tablespace_is_found_and_one_that_can_grow_is_not(admin, app, dsn, monitor):
    folder = execute(admin, "select file_name from dba_data_files fetch first 1 row only")[0][0]
    folder = folder.rsplit("/", 1)[0]
    for name, growth in (("full_ts", "off"), ("growing_ts", "on next 1M maxsize 1G")):
        execute(admin, f"create tablespace {name} datafile '{folder}/{name}.dbf' size 10M"
                       f" autoextend {growth}")
    try:
        for name in ("full_ts", "growing_ts"):
            execute(app, f"create table in_{name} (x varchar2(4000)) tablespace {name}")
            with pytest.raises(oracledb.DatabaseError, match="ORA-") if name == "full_ts" else _ok():
                execute(app, f"insert into in_{name} select rpad('x', 4000) from dual"
                             " connect by level <= 3000")
            if name == "full_ts":
                _fill(app, f"in_{name}")
        deadline = time.monotonic() + 60
        while not (found := run(dsn, monitor, "tablespaces")) and time.monotonic() < deadline:
            time.sleep(2)
        [full] = found
        assert full.object == "FULL_TS" and full.severity in (WARNING, CRITICAL)
        assert full.values["size_bytes"] == 10 * MB
    finally:
        for name in ("full_ts", "growing_ts"):
            execute(admin, f"drop tablespace {name} including contents and datafiles")


class _ok:
    def __enter__(self):
        return self

    def __exit__(self, *error):
        return False


def _fill(conn, table):
    for _ in range(3000):
        try:
            execute(conn, f"insert into {table} values (rpad('x', 4000))")
        except oracledb.DatabaseError:
            return
    raise AssertionError("the tablespace did not fill up")


def test_full_recovery_area_is_found(root, dsn, monitor):
    [none] = run(dsn, monitor, "recovery")
    assert none.severity == INFO and "no recovery area" in none.message
    folder = execute(root, "select name from v$datafile fetch first 1 row only")[0][0]
    folder = folder.rsplit("/", 1)[0]
    before = {row[0] for row in execute(root, "select group# from v$log")}
    execute(root, "alter system set db_recovery_file_dest_size = 220M scope = memory")
    execute(root, f"alter system set db_recovery_file_dest = '{folder}' scope = memory")
    try:
        execute(root, "alter database add logfile size 200M")
        [found] = run(dsn, monitor, "recovery")
        assert found.severity == WARNING and found.object == folder
        assert found.values["used_pct"] == pytest.approx(91, abs=1)
    finally:
        for (group,) in execute(root, "select group# from v$log"):
            if group not in before:
                execute(root, f"alter database drop logfile group {group}")
        execute(root, "alter system set db_recovery_file_dest = '' scope = memory")


def test_checks_cannot_write(admin, app, dsn):
    execute(app, "create table t (i number)")
    with connect(dsn, "app", PASSWORD) as conn, read_only_transaction(conn):
        with pytest.raises(oracledb.DatabaseError, match="ORA-01456"):
            execute(conn, "insert into t values (1)")


def test_a_check_that_takes_too_long_does_not_stop_the_others(dsn, monitor):
    def slow(conn, thresholds):
        execute(conn, "begin dbms_session.sleep(20); end;")

    started = time.monotonic()
    with connect(dsn, monitor, PASSWORD, timeout_seconds=2) as conn:
        found = run_checks(conn, Thresholds(), {"slow": slow, "recovery": CHECKS["recovery"]})
    assert time.monotonic() - started < 15
    assert found[0].severity == SKIPPED and "--timeout" in found[0].next_step
    assert found[1].check == "recovery" and found[1].severity == INFO


def test_command_line(dsn, monitor, monkeypatch):
    monkeypatch.setenv("DBHEALTH_ORACLE_PASSWORD", PASSWORD)
    r = CliRunner().invoke(main, ["check", "oracle", "--dsn", dsn, "--user", monitor,
                                  "--timeout", "60", "--skip", "queries", "--json"])
    report = json.loads(r.stdout)
    print(report)
    assert r.exit_code == 0 and report["assessment_complete"] is True
    assert report["checks"] == {"queries": "excluded", "indexes": "completed",
                                "tablespaces": "completed", "recovery": "completed"}
    assert report["engine"] == "oracle" and report["container"] == "FREEPDB1"


def test_wrong_password_is_reported_without_it(dsn, monitor, monkeypatch):
    monkeypatch.setenv("DBHEALTH_ORACLE_PASSWORD", "Wrong_word_1")
    r = CliRunner().invoke(main, ["check", "oracle", "--dsn", dsn, "--user", monitor])
    assert r.exit_code == 3 and "ORA-01017" in r.stderr and "Wrong_word_1" not in r.stderr
