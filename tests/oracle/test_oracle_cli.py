"""Command line of `dbhealth check oracle`, without a database."""

import sys

import pytest
from click.testing import CliRunner

from dbhealth.cli import main

pytest.importorskip("oracledb")
LOGIN = ["--dsn", "127.0.0.1:1/none", "--user", "dbhealth", "--connect-timeout", "2"]


@pytest.fixture(autouse=True)
def password(monkeypatch):
    monkeypatch.setenv("DBHEALTH_ORACLE_PASSWORD", "s3cret-word")


def dbhealth(*arguments):
    return CliRunner().invoke(main, ["check", "oracle", *arguments])


def assert_stopped(result, text):
    assert result.exit_code == 3 and result.stdout == ""
    assert text in result.stderr and len(result.stderr.strip().splitlines()) == 1
    assert "s3cret-word" not in result.stderr


def test_unreachable_server():
    assert_stopped(dbhealth(*LOGIN), "cannot connect")


def test_no_password_and_no_terminal(monkeypatch):
    monkeypatch.delenv("DBHEALTH_ORACLE_PASSWORD")
    assert_stopped(dbhealth(*LOGIN), "DBHEALTH_ORACLE_PASSWORD")


@pytest.mark.parametrize("arguments", [
    ["--dsn", "dbhealth/s3cret-word@db/pdb", "--user", "dbhealth"],
    ["--dsn", "db/pdb", "--user", "dbhealth/s3cret-word"],
])
def test_password_on_the_command_line_is_refused_and_not_repeated(arguments):
    assert_stopped(dbhealth(*arguments), "password")


def test_driver_not_installed(monkeypatch):
    monkeypatch.setitem(sys.modules, "oracledb", None)
    for name in [n for n in sys.modules if n.startswith("dbhealth.engines.oracle.")]:
        monkeypatch.delitem(sys.modules, name)
    assert_stopped(dbhealth(*LOGIN), 'pip install "dbhealth[oracle]"')


def test_wrong_usage_exits_3():
    assert dbhealth("--user", "x").exit_code == 3
    assert dbhealth(*LOGIN, "--skip", "bloat").exit_code == 3
    every = [part for name in ("queries", "indexes", "tablespaces", "recovery")
             for part in ("--skip", name)]
    assert dbhealth(*LOGIN, *every).exit_code == 3
