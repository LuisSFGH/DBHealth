"""Run checks that cannot change the database or hold it up for long."""

from collections.abc import Iterator
from contextlib import contextmanager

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


class ReadOnlyConnection(psycopg.Connection):
    """Every setting lasts for one transaction only.

    A pooler in transaction mode shares server connections between applications,
    so a setting made for the session would stay behind and reach the others.
    """

    timeout_seconds: int
    lock_timeout_seconds: int

    @contextmanager
    def read_only_transaction(self) -> Iterator[None]:
        """Run the statements of one check, within the limits."""
        with self.transaction():
            # The path keeps catalog functions from resolving through user schemas.
            self.execute(
                "select pg_catalog.set_config('search_path', 'pg_catalog, pg_temp', true),"
                " pg_catalog.set_config('statement_timeout', %s, true),"
                " pg_catalog.set_config('lock_timeout', %s, true)",
                (f"{self.timeout_seconds}s", f"{self.lock_timeout_seconds}s"),
            )
            yield


def connect(dsn: str, timeout_seconds: int = 10,
            connect_timeout_seconds: int = CONNECT_TIMEOUT_SECONDS,
            lock_timeout_seconds: int = LOCK_TIMEOUT_SECONDS) -> ReadOnlyConnection:
    # Without client_encoding, text from an SQL_ASCII database arrives as bytes.
    # Prepared statements would outlive the transaction, so there are none.
    conn = ReadOnlyConnection.connect(
        dsn, autocommit=True, row_factory=dict_row, prepare_threshold=None,
        connect_timeout=connect_timeout_seconds, client_encoding="UTF8",
    )
    try:
        require_supported_version(conn.info.server_version)
        # Makes transaction() send BEGIN READ ONLY, which options in the user's
        # DSN cannot override; it changes nothing on the server by itself.
        conn.read_only = True
    except BaseException:
        conn.close()
        raise
    conn.timeout_seconds = timeout_seconds
    conn.lock_timeout_seconds = lock_timeout_seconds
    return conn
