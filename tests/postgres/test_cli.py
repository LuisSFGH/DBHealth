import json
import os
import subprocess
import sys
from pathlib import Path

import psycopg
import pytest
from click.testing import CliRunner
from psycopg.conninfo import conninfo_to_dict, make_conninfo

from dbhealth import cli


def dbhealth(*arguments, **environment):
    return CliRunner(env=environment).invoke(cli.main, ["check", "postgres", *arguments])


@pytest.fixture
def config(tmp_path):
    def write(text):
        path = tmp_path / "dbhealth.toml"
        path.write_text(text)
        return str(path)

    return write


@pytest.fixture
def bloated(admin, schema):
    admin.execute('create table "Order Items" (id int, note text) with (autovacuum_enabled = off)')
    admin.execute('insert into "Order Items" select i, repeat(\'x\', 200)'
                  " from generate_series(1, 20000) i")
    admin.execute('delete from "Order Items" where id % 2 = 0')
    admin.execute('vacuum analyze "Order Items"')
    return f'{schema}."Order Items"'


def findings(result, check):
    return [x for x in json.loads(result.stdout)["findings"] if x["check"] == check]


def assert_could_not_run(result):
    assert result.exit_code == 3
    assert result.stdout == ""
    assert len(result.stderr.strip().splitlines()) == 1


def test_bad_login_hides_password():
    r = dbhealth("--dsn", "host=/nonexistent user=x password=s3cret")
    assert_could_not_run(r)
    assert "s3cret" not in r.output and "/nonexistent" in r.output


@pytest.mark.parametrize("dsn", [
    "password=s3cret nonsense",
    "postgresql://user:x@s3cret@/db?host=/nonexistent",
    "postgresql://user:s3cret/x@localhost/db",
    "postgresql://user:x?s3cret@localhost/db",
    "postgresql://user:x#s3cret@localhost/db",
])
def test_malformed_dsn_hides_password(dsn):
    r = dbhealth("--dsn", dsn)
    assert_could_not_run(r)
    assert "s3cret" not in r.output and "not valid" in r.output


def test_ordinary_url_is_accepted():
    r = dbhealth("--dsn", "postgresql://user:p%40ss@/db?host=/nonexistent")
    assert_could_not_run(r)
    assert "/nonexistent" in r.output


def test_healthy_database(monitor_dsn):
    r = dbhealth("--dsn", monitor_dsn)
    assert r.exit_code == 0 and "No problems found" in r.output


def test_json_and_warning_exit_code(bloated, primary_dsn, config):
    path = config("bloat_warning_mb = 1")
    r = dbhealth("--dsn", primary_dsn, "--config", path, "--json")
    assert r.exit_code == 1 and json.loads(r.stdout)["findings"]
    assert [x["object"] for x in findings(r, "bloat")] == [bloated]


def test_critical_exit_code(bloated, primary_dsn, config):
    path = config("bloat_warning_mb = 1\nbloat_critical_mb = 1\nbloat_critical_pct = 40")
    assert dbhealth("--dsn", primary_dsn, "--config", path).exit_code == 2


def test_exact_replaces_the_estimate_and_keeps_other_checks(bloated, monitor_dsn):
    r = dbhealth("--dsn", monitor_dsn, "--exact", bloated, "--json")
    [found] = findings(r, "bloat")
    assert found["object"] == bloated and "measured" in found["message"]
    assert findings(r, "replication")


def test_connection_from_environment(monitor_dsn):
    parts = conninfo_to_dict(monitor_dsn)
    r = dbhealth(PGHOST=parts["host"], PGPORT=str(parts["port"]),
                 PGUSER=parts["user"], PGDATABASE=parts["dbname"])
    assert r.exit_code == 0


@pytest.mark.parametrize("text,named", [
    ("query_warn = 50", "query_warn"),
    ('query_warning_ms = "slow"', "query_warning_ms"),
    ("query_limit = -1", "query_limit"),
    ("not toml", "dbhealth.toml"),
])
def test_bad_config_exits_3(config, text, named):
    r = dbhealth("--config", config(text))
    assert_could_not_run(r)
    assert named in r.stderr


def test_missing_config_exits_3():
    r = dbhealth("--config", "/nonexistent.toml")
    assert_could_not_run(r)
    assert "/nonexistent.toml" in r.stderr


@pytest.mark.parametrize("arguments", [["--nope"], ["--timeout", "0"], ["--timeout", "soon"]])
def test_wrong_usage_is_not_mistaken_for_critical(arguments):
    assert dbhealth(*arguments).exit_code == 3


def test_lost_connection_exits_3(primary_dsn, monkeypatch):
    def lose_connection(conn, thresholds):
        conn.execute("select pg_terminate_backend(pg_backend_pid())")

    monkeypatch.setitem(cli.CHECKS, "queries", lose_connection)
    r = dbhealth("--dsn", primary_dsn)
    assert r.exit_code == 3
    assert "connection was lost" in r.stderr
    assert "No problems found" not in r.output


def test_database_without_an_encoding(bare_dsn, config):
    """SQL_ASCII databases can hold bytes that are not valid text."""
    path = config("query_warning_ms = 20\nquery_min_calls = 1\nindex_min_mb = 0")
    dsn = make_conninfo(bare_dsn, dbname="no_encoding")
    with psycopg.connect(bare_dsn, autocommit=True) as conn:
        conn.execute("create database no_encoding encoding 'SQL_ASCII' locale 'C'"
                     " template template0")
    with psycopg.connect(dsn, autocommit=True) as conn:
        conn.execute("create extension pg_stat_statements")
        conn.execute("create table orders (customer int)")
        conn.execute("create index orders_old_idx on orders (customer)")
        conn.execute("select pg_sleep(0.05)")
        r = dbhealth("--dsn", dsn, "--config", path, "--json", "--show-query-text")
        assert "pg_sleep" in findings(r, "queries")[0]["message"]

        conn.execute(b'select pg_sleep(0.05), 1 as "caf\xe9"')
        r = dbhealth("--dsn", dsn, "--config", path, "--json", "--show-query-text")
        assert [x["severity"] for x in findings(r, "queries")] == ["SKIPPED"]
        assert [x["object"] for x in findings(r, "indexes")] == ["public.orders_old_idx"]


def test_incomplete_exit_and_context(bare_dsn):
    r = dbhealth("--dsn", bare_dsn, "--json")
    assert r.exit_code == 4, r.output
    report = json.loads(r.stdout)
    assert report["status"] == "INCOMPLETE"
    assert report["assessment_complete"] is False
    assert report["checks"]["queries"] == "skipped"
    assert report["context"]["engine"] == "postgres"
    assert report["context"]["server_role"] == "primary"
    assert report["summary"]["checks_total"] == 5
    assert report["checks"]["slots"] == "completed"


@pytest.mark.parametrize("error", [RuntimeError("boom"), OSError(28, "No space left on device"),
                                   BrokenPipeError(32, "Broken pipe"), KeyboardInterrupt()])
def test_a_crash_is_not_mistaken_for_a_warning(primary_dsn, monkeypatch, error):
    def crash(conn, thresholds):
        raise error

    monkeypatch.setitem(cli.CHECKS, "queries", crash)
    assert_could_not_run(dbhealth("--dsn", primary_dsn))


@pytest.mark.skipif(not Path("/dev/full").exists(), reason="needs /dev/full")
@pytest.mark.parametrize("unbuffered", ["", "1"])
def test_report_that_cannot_be_written_exits_3(primary_dsn, unbuffered):
    with open("/dev/full", "w") as full:
        r = subprocess.run([sys.executable, "-c", "from dbhealth.cli import main; main()",
                            "check", "postgres", "--dsn", primary_dsn],
                           stdout=full, stderr=subprocess.PIPE, text=True,
                           env={**os.environ, "PYTHONPATH": str(Path(cli.__file__).parents[1]),
                                "PYTHONUNBUFFERED": unbuffered})
    assert r.returncode == 3
    assert "No space left" in r.stderr and len(r.stderr.strip().splitlines()) == 1


def test_a_check_left_out_on_purpose_does_not_make_the_report_incomplete(bloated, monitor_dsn):
    """pg_monitor alone cannot read the statistics that the bloat estimate needs."""
    assert dbhealth("--dsn", monitor_dsn).exit_code == 4
    r = dbhealth("--dsn", monitor_dsn, "--skip", "bloat", "--json")
    report = json.loads(r.stdout)
    assert r.exit_code == 0 and report["status"] == "HEALTHY", r.stdout
    assert report["assessment_complete"] is True
    assert report["checks"]["bloat"] == "excluded"
    assert report["summary"]["checks_total"] == report["summary"]["checks_completed"] == 4
    assert report["summary"]["checks_excluded"] == 1


def test_text_report_names_the_checks_left_out(bloated, monitor_dsn):
    r = dbhealth("--dsn", monitor_dsn, "--skip", "bloat", "--skip", "slots")
    assert r.exit_code == 0
    assert "Checks completed: 3/3. Left out: bloat, slots." in r.stdout


def test_leaving_out_one_check_does_not_hide_that_another_failed(bare_dsn):
    assert dbhealth("--dsn", bare_dsn, "--skip", "bloat").exit_code == 4


@pytest.mark.parametrize("arguments,named", [
    (["--skip", "nope"], "nope"),
    (["--skip", "bloat", "--exact", "public.t"], "--exact"),
    (["--skip", "queries", "--show-query-text"], "--show-query-text"),
    (["--skip", "replication", "--expected-replica", "r"], "--expected-replica"),
    ([part for name in cli.CHECKS for part in ("--skip", name)], "every check"),
])
def test_contradicting_skip_is_wrong_usage(arguments, named):
    r = dbhealth(*arguments)
    assert r.exit_code == 3 and named in r.stderr
