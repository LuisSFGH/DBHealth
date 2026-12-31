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


def assert_no_missing_grants(findings):
    # A PDB may not expose a database-wide FRA record even with all grants.
    for finding in findings:
        if finding.severity == SKIPPED:
            assert finding.check == "recovery" and "visibility" in finding.next_step


def test_the_documented_login_can_run_every_check(dsn, monitor):
    assert_no_missing_grants(run(dsn, monitor))


def test_missing_grants_are_named_and_enough(admin, dsn, newcomer):
    found = run(dsn, newcomer)
    assert [x.severity for x in found] == [SKIPPED] * len(CHECKS)
    for skipped in found:
        assert "GRANT SELECT ON" in skipped.next_step, skipped
        _, _, commands = skipped.next_step.partition("run: ")
        for command in commands.split(";"):
            if command.strip():
                execute(admin, command)
    assert_no_missing_grants(run(dsn, newcomer))


def count_pairs(marker, rows):
    """Work for the server; the time spent in SLEEP would not count."""
    return (f"select /* {marker} */ count(*) from (select level n from dual connect by level <= {rows}) a,"
            f" (select level n from dual connect by level <= {rows}) b where mod(a.n * b.n, 7) = 3")


def sql_id(admin, marker):
    [[found]] = execute(admin, "select sql_id from v$sqlstats where sql_text like :m"
                               " and sql_text not like '%v$sqlstats%'", {"m": f"%{marker}%"})
    return found


def test_slow_sql_is_found_but_not_that_of_oracle_itself(admin, app, dsn, monitor):
    for conn, marker in ((app, "app_slow"), (admin, "sys_slow")):
        for _ in range(4):
            execute(conn, count_pairs(marker, 3000))
    found = run(dsn, monitor, "queries", query_warning_ms=20, query_critical_ms=60_000,
                query_min_calls=4, query_limit=100)
    names = [x.object for x in found]
    assert sql_id(admin, "app_slow") in names and sql_id(admin, "sys_slow") not in names
    [slow] = [x for x in found if x.object == sql_id(admin, "app_slow")]
    assert slow.severity == WARNING and slow.values["calls"] == 4
    assert slow.values["mean_ms"] == pytest.approx(slow.values["total_ms"] / 4)


def test_sql_shared_by_app_and_system_is_not_hidden(admin, app, dsn, monitor):
    # A SQL ID identifies text, not a child cursor. Oracle can reuse a child
    # across schemas, so merely executing the same text as two users does not
    # guarantee two distinct parsing_schema_name values in V$SQL.
    # Force different optimizer environments AND bind data types while keeping
    # the SQL text identical. Use the disposable app session for the change.
    [[admin_mode]] = execute(admin, "select value from v$parameter where name = 'optimizer_mode'")
    app_mode = "first_rows_1" if admin_mode.upper() != "FIRST_ROWS_1" else "all_rows"
    execute(app, f"alter session set optimizer_mode = {app_mode}")
    statement = count_pairs("mixed_cursor_scope", 3000).removesuffix("= 3") + "= :remainder"
    for conn, value in ((admin, 3), (app, "3")):
        for _ in range(2):
            execute(conn, statement, {"remainder": value})
    target = sql_id(admin, "mixed_cursor_scope")
    cursors = execute(admin, """
        select distinct parsing_schema_name
        from v$sql where sql_id = :id
    """, {"id": target})
    schemas = {row[0] for row in cursors}
    assert {"APP", "SYS"} <= schemas, f"mixed-cursor fixture not established: {schemas}"
    found = run(dsn, monitor, "queries", query_warning_ms=1, query_min_calls=2, query_limit=1000)
    [shared] = [x for x in found if x.object == target]
    assert shared.values["cursor_scope"] == "mixed"
    assert "aggregate statistics" in shared.message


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


def test_an_index_in_use_is_not_a_candidate(app, dsn, monitor):
    """Oracle writes down index usage only every 15 minutes, so this can take a while.

    The index is used all that time: usage is sampled, and 300 queries within a
    fraction of a second were missed on 2 of 6 databases.
    """
    execute(app, "create table orders (a number, b varchar2(100))")
    execute(app, "insert into orders select level, rpad('x', 100) from dual connect by level <= 20000")
    execute(app, "create index used_i on orders (a)")
    execute(app, "create index idle_i on orders (b)")
    deadline = time.monotonic() + 17 * 60
    while True:
        for number in range(20):
            execute(app, "select /*+ index(o used_i) */ b from orders o where a = :a", {"a": number})
        names = {x.object for x in run(dsn, monitor, "indexes", index_min_mb=0)}
        if "APP.USED_I" not in names or time.monotonic() > deadline:
            break
        time.sleep(5)
    assert names == {"APP.IDLE_I"}


def test_full_tablespace_is_found_and_one_that_can_grow_is_not(admin, app, dsn, monitor):
    folder = execute(admin, "select file_name from dba_data_files fetch first 1 row only")[0][0]
    folder = folder.rsplit("/", 1)[0]
    for name, growth in (("full_ts", "off"), ("growing_ts", "on next 1M maxsize 1G")):
        execute(admin, f"create tablespace {name} datafile '{folder}/{name}.dbf' size 10M"
                       f" autoextend {growth}")
    try:
        for name in ("full_ts", "growing_ts"):
            execute(app, f"create table in_{name} (x varchar2(4000)) tablespace {name}")
            fill(app, f"in_{name}", rows=3000)
        deadline = time.monotonic() + 60
        while not (found := run(dsn, monitor, "tablespaces")) and time.monotonic() < deadline:
            time.sleep(2)
        [full] = found
        assert full.object == "FULL_TS" and full.severity in (WARNING, CRITICAL)
        assert full.values["size_bytes"] == 10 * MB
    finally:
        for name in ("full_ts", "growing_ts"):
            execute(admin, f"drop tablespace {name} including contents and datafiles")


def fill(conn, table, rows):
    """Row by row, so that a full tablespace keeps what fitted."""
    for _ in range(rows):
        try:
            execute(conn, f"insert into {table} values (rpad('x', 4000))")
        except oracledb.DatabaseError as error:
            assert "ORA-01653" in str(error)
            return


def test_full_recovery_area_is_found(root, dsn, monitor):
    [none] = run(dsn, monitor, "recovery")
    assert none.severity in (INFO, SKIPPED)
    if none.severity == SKIPPED:
        assert "visibility" in none.next_step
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
        execute(conn, count_pairs("endless", 1_000_000))

    started = time.monotonic()
    with connect(dsn, monitor, PASSWORD, timeout_seconds=2) as conn:
        found = run_checks(conn, Thresholds(), {"slow": slow, "recovery": CHECKS["recovery"]})
    assert time.monotonic() - started < 15
    assert found[0].severity == SKIPPED and "--timeout" in found[0].next_step
    assert found[1].check == "recovery" and found[1].severity in (INFO, SKIPPED)


def test_command_line(dsn, monitor, monkeypatch):
    monkeypatch.setenv("DBHEALTH_ORACLE_PASSWORD", PASSWORD)
    r = CliRunner().invoke(main, ["check", "oracle", "--dsn", dsn, "--user", monitor,
                                  "--timeout", "60", "--skip", "queries", "--json"])
    report = json.loads(r.stdout)
    assert r.exit_code in (0, 4)
    assert report["assessment_complete"] is (r.exit_code == 0)
    assert report["checks"]["queries"] == "excluded"
    assert report["checks"]["indexes"] == report["checks"]["tablespaces"] == "completed"
    assert report["checks"]["recovery"] == ("completed" if r.exit_code == 0 else "partial")
    assert report["context"]["monitoring_scope"] == "connected_instance"
    assert report["context"]["instance_name"]
    assert report["context"]["instance_id"]
    assert report["context"]["engine"] == "oracle"
    assert report["context"]["container"] == "FREEPDB1"


def test_wrong_password_is_reported_without_it(dsn, monitor, monkeypatch):
    monkeypatch.setenv("DBHEALTH_ORACLE_PASSWORD", "Wrong_word_1")
    r = CliRunner().invoke(main, ["check", "oracle", "--dsn", dsn, "--user", monitor])
    assert r.exit_code == 3 and "ORA-01017" in r.stderr and "Wrong_word_1" not in r.stderr
