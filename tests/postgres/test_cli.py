import json

import pytest
from click.testing import CliRunner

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
    path = config("bloat_critical_mb = 1\nbloat_critical_pct = 40")
    assert dbhealth("--dsn", primary_dsn, "--config", path).exit_code == 2


def test_exact_replaces_the_estimate_and_keeps_other_checks(bloated, monitor_dsn):
    r = dbhealth("--dsn", monitor_dsn, "--exact", bloated, "--json")
    [found] = findings(r, "bloat")
    assert found["object"] == bloated and "measured" in found["message"]
    assert findings(r, "replication")


def test_connection_from_environment(monitor_dsn):
    from psycopg.conninfo import conninfo_to_dict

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
