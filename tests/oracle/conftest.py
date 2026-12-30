"""A disposable Oracle AI Database Free, named by DBHEALTH_TEST_ORACLE_HOST.

The tests create and drop users, tablespaces and log files. Never point them at a
database that matters.
"""

import os

import pytest
from oracle_helpers import PASSWORD, execute


@pytest.fixture(scope="session")
def server():
    host = os.environ.get("DBHEALTH_TEST_ORACLE_HOST")
    if not host:
        pytest.skip("DBHEALTH_TEST_ORACLE_HOST is not set")
    return host


def _sys(server, service):
    import oracledb

    conn = oracledb.connect(
        user="sys", password=os.environ["DBHEALTH_TEST_ORACLE_SYS_PASSWORD"],
        dsn=f"{server}/{service}", mode=oracledb.AUTH_MODE_SYSDBA,
    )
    conn.autocommit = True
    return conn


@pytest.fixture(scope="session")
def dsn(server):
    return f"{server}/FREEPDB1"


@pytest.fixture(scope="session")
def root(server):
    """SYS in the container that holds the settings of the whole database."""
    with _sys(server, "FREE") as conn:
        yield conn


@pytest.fixture(scope="session")
def admin(server):
    """SYS in the pluggable database that the checks look at."""
    with _sys(server, "FREEPDB1") as conn:
        yield conn


def _user(admin, name, *privileges):
    execute(admin, f"drop user if exists {name} cascade")
    execute(admin, f'create user {name} identified by "{PASSWORD}"')
    for privilege in ("create session", *privileges):
        execute(admin, f"grant {privilege} to {name}")
    return name


@pytest.fixture(scope="session")
def monitor(admin):
    """The documented login: it may connect and read the listed views, nothing else."""
    from dbhealth.engines.oracle.checks import VIEWS

    name = _user(admin, "dbhealth")
    for view in sorted({view for views in VIEWS.values() for view in views}):
        execute(admin, f"grant select on {view} to {name}")
    yield name
    execute(admin, f"drop user {name} cascade")


@pytest.fixture
def newcomer(admin):
    """A login without any of the grants."""
    yield _user(admin, "newcomer")
    execute(admin, "drop user newcomer cascade")


@pytest.fixture
def app(admin, dsn):
    """An application with its own tables."""
    import oracledb

    _user(admin, "app", "create table", "unlimited tablespace")
    with oracledb.connect(user="app", password=PASSWORD, dsn=dsn) as conn:
        conn.autocommit = True
        yield conn
    execute(admin, "drop user app cascade")
