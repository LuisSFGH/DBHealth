"""Temporary PostgreSQL servers: a primary and a streaming standby.

The binaries come from PG_BINDIR, or from `pg_config --bindir`.
"""

import os
import shutil
import subprocess
import tempfile
from contextlib import contextmanager
from pathlib import Path

import psycopg
import pytest
from psycopg import sql
from psycopg.conninfo import make_conninfo

PRIMARY_PORT = 54329
STANDBY_PORT = 54330
PLAIN_PORT = 54331
ARCHIVE_PORT = 54332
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


def start(bindir, data, port, *options):
    log = data.with_suffix(".log")
    run(bindir / "pg_ctl", "start", "-w", "-D", data, "-l", log, "-o", " ".join([f"-p {port}", *options]))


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


@contextmanager
def new_server(bindir, server_dir, name, port, *options):
    """Create and start a server; gives the superuser's DSN."""
    data = server_dir / name
    run(bindir / "initdb", "-D", data, "-U", SUPERUSER, "-A", "trust", "-E", "UTF8", "--no-sync")
    with open(data / "postgresql.conf", "a") as file:
        file.write(SETTINGS.format(socket_dir=server_dir))
    try:
        start(bindir, data, port, *options)
        yield make_conninfo(host=str(server_dir), port=port, user=SUPERUSER, dbname="postgres")
    finally:
        stop(bindir, data)


@pytest.fixture(scope="session")
def bare_dsn(bindir, server_dir):
    """Superuser on the primary, in a database without any extensions."""
    with new_server(bindir, server_dir, "primary", PRIMARY_PORT) as dsn:
        yield dsn


@pytest.fixture(scope="session")
def not_preloaded_dsn(bindir, server_dir):
    """A server where pg_stat_statements was created but never preloaded."""
    options = "-c shared_preload_libraries="
    with new_server(bindir, server_dir, "plain", PLAIN_PORT, options) as dsn:
        with psycopg.connect(dsn) as conn:
            conn.execute("create extension pg_stat_statements")
        yield dsn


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


@contextmanager
def new_standby(bindir, server_dir, primary_dsn, name, port, *options):
    """Copy the primary and start the copy as a standby; gives the superuser's DSN."""
    data = server_dir / name
    source = make_conninfo(primary_dsn, dbname=None, application_name="replica1")
    run(bindir / "pg_basebackup", "-D", data, "-R", "-X", "stream", "-c", "fast",
        "--no-sync", "-d", source)
    try:
        start(bindir, data, port, *options)
        yield make_conninfo(primary_dsn, port=port)
    finally:
        stop(bindir, data)


@pytest.fixture(scope="session")
def standby_dsn(bindir, server_dir, primary_dsn):
    with new_standby(bindir, server_dir, primary_dsn, "standby", STANDBY_PORT) as dsn:
        yield dsn


@pytest.fixture(scope="session")
def archive_standby_dsn(bindir, server_dir, primary_dsn):
    """A standby that never streams, as when it restores from archived files."""
    options = "-c primary_conninfo="
    with new_standby(
        bindir, server_dir, primary_dsn, "archive", ARCHIVE_PORT, options
    ) as dsn:
        yield dsn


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
