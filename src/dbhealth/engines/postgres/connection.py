"""Open a session that cannot change the database or hold it up for long."""

import psycopg
from psycopg.rows import dict_row

MINIMUM_VERSION = 140000
LOCK_TIMEOUT_SECONDS = 1
CONNECT_TIMEOUT_SECONDS = 5


class UnsupportedServer(Exception):
    """The server is older than PostgreSQL 14."""


def require_supported_version(version: int) -> None:
    """`version` is PostgreSQL's own number, for example 160003 for 16.3."""
    if version < MINIMUM_VERSION:
        raise UnsupportedServer(
            f"PostgreSQL {version // 10000}.{version % 10000} is not supported; "
            f"version {MINIMUM_VERSION // 10000} or later is required"
        )


def connect(dsn: str, timeout_seconds: int = 10,
            connect_timeout_seconds: int = CONNECT_TIMEOUT_SECONDS,
            lock_timeout_seconds: int = LOCK_TIMEOUT_SECONDS) -> psycopg.Connection:
    conn = psycopg.connect(dsn, autocommit=True, row_factory=dict_row,
                           connect_timeout=connect_timeout_seconds)
    try:
        require_supported_version(conn.info.server_version)
        # SET after connecting, so that options in the user's DSN survive but
        # cannot make the session writable.
        conn.execute("set default_transaction_read_only = on")
        # Do not resolve unqualified catalog functions through user schemas.
        conn.execute("set search_path = pg_catalog, pg_temp")
        # Otherwise text from an SQL_ASCII database arrives as bytes.
        conn.execute("set client_encoding = 'UTF8'")
        for name, seconds in [
            ("statement_timeout", timeout_seconds),
            ("lock_timeout", lock_timeout_seconds),
        ]:
            conn.execute("select pg_catalog.set_config(%s, %s, false)", (name, f"{seconds}s"))
    except BaseException:
        conn.close()
        raise
    return conn
