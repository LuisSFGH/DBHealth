"""Run checks that cannot change the database or hold it up for long."""

from collections.abc import Iterator
from contextlib import contextmanager, suppress

import oracledb

OLDEST_VERSION = 19


class UnsupportedServer(Exception):
    pass


def connect(dsn: str, user: str, password: str, timeout_seconds: int = 10,
            connect_timeout_seconds: int = 5) -> oracledb.Connection:
    conn = oracledb.connect(
        user=user, password=password, dsn=dsn, tcp_connect_timeout=connect_timeout_seconds
    )
    try:
        require_supported_version(conn.version)
        conn.call_timeout = timeout_seconds * 1000
    except BaseException:
        conn.close()
        raise
    return conn


def require_supported_version(version: str) -> None:
    if int(version.split(".")[0]) < OLDEST_VERSION:
        raise UnsupportedServer(f"Oracle {OLDEST_VERSION} or later is needed; this is {version}")


@contextmanager
def read_only_transaction(conn: oracledb.Connection) -> Iterator[None]:
    with conn.cursor() as cursor:
        cursor.execute("set transaction read only")
    try:
        yield
    finally:
        with suppress(oracledb.Error):  # keep the first error if the connection is gone
            conn.rollback()
