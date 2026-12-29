"""Temporary PostgreSQL servers: a primary and a streaming standby.

The binaries come from PG_BINDIR, or from `pg_config --bindir`.
"""

import os
import shutil
import subprocess
import tempfile
from pathlib import Path

import psycopg
import pytest
from psycopg import sql
from psycopg.conninfo import make_conninfo

PRIMARY_PORT = 54329
STANDBY_PORT = 54330
SUPERUSER = "dbhealth_admin"

SETTINGS = """
listen_addresses = ''
unix_socket_directories = '{socket_dir}'
shared_preload_libraries = 'pg_stat_statements'
fsync = off
"""


def run(*command):
    result = subprocess.run(
        [str(part) for part in command],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )
    if result.returncode != 0:
        pytest.fail(f"{Path(command[0]).name} failed:\n{result.stdout}", pytrace=False)
    return result.stdout


def start(bindir, data, port):
    log = data.with_suffix(".log")
    run(bindir / "pg_ctl", "start", "-w", "-D", data, "-l", log, "-o", f"-p {port}")


def stop(bindir, data):
    if (data / "postmaster.pid").exists():
        run(bindir / "pg_ctl", "stop", "-w", "-m", "immediate", "-D", data)


@pytest.fixture(scope="session")
def bindir():
    if os.geteuid() == 0:
        pytest.fail("run the tests as a non-root user", pytrace=False)
    configured = os.environ.get("PG_BINDIR")
    return Path(configured or run("pg_config", "--bindir").strip())


@pytest.fixture(scope="session")
def server_dir():
    # Not tmp_path: the path of a Unix socket must stay under about 100 characters.
    directory = Path(tempfile.mkdtemp(prefix="dbhealth-"))
    yield directory
    shutil.rmtree(directory, ignore_errors=True)


@pytest.fixture(scope="session")
def bare_dsn(bindir, server_dir):
    """Superuser on the primary, in a database without any extensions."""
    data = server_dir / "primary"
    run(bindir / "initdb", "-D", data, "-U", SUPERUSER, "-A", "trust", "-E", "UTF8", "--no-sync")
    with open(data / "postgresql.conf", "a") as file:
        file.write(SETTINGS.format(socket_dir=server_dir))
    dsn = make_conninfo(host=str(server_dir), port=PRIMARY_PORT, user=SUPERUSER, dbname="postgres")
    try:
        start(bindir, data, PRIMARY_PORT)
        yield dsn
    finally:
        stop(bindir, data)


@pytest.fixture(scope="session")
def primary_dsn(bare_dsn):
    """Superuser on the primary, in a database with the extensions."""
    with psycopg.connect(bare_dsn, autocommit=True) as conn:
        conn.execute("create role monitor login")
        conn.execute("grant pg_monitor to monitor")
        conn.execute("create database app")
    dsn = make_conninfo(bare_dsn, dbname="app")
    with psycopg.connect(dsn, autocommit=True) as conn:
        conn.execute("create extension pg_stat_statements")
        conn.execute("create extension pgstattuple")
    return dsn


@pytest.fixture(scope="session")
def monitor_dsn(primary_dsn):
    """The documented login: a member of pg_monitor and nothing else."""
    return make_conninfo(primary_dsn, user="monitor")


@pytest.fixture(scope="session")
def standby_dsn(bindir, server_dir, primary_dsn):
    data = server_dir / "standby"
    source = make_conninfo(primary_dsn, dbname=None, application_name="replica1")
    run(bindir / "pg_basebackup", "-D", data, "-R", "-X", "stream", "-c", "fast",
        "--no-sync", "-d", source)
    try:
        start(bindir, data, STANDBY_PORT)
        yield make_conninfo(primary_dsn, port=STANDBY_PORT)
    finally:
        stop(bindir, data)


@pytest.fixture
def schema():
    return "work"


@pytest.fixture
def admin(primary_dsn, schema):
    """A writable connection whose tables land in a new schema."""
    name = sql.Identifier(schema)
    with psycopg.connect(primary_dsn, autocommit=True) as conn:
        conn.execute(sql.SQL("create schema {}").format(name))
        conn.execute(sql.SQL("set search_path = {}, public").format(name))
        try:
            yield conn
        finally:
            conn.execute(sql.SQL("drop schema {} cascade").format(name))
