"""The `dbhealth` command."""

import re
import sys
from contextlib import contextmanager
from functools import partial
from pathlib import Path
from typing import NoReturn

import click
import psycopg

from dbhealth.core.findings import exit_code
from dbhealth.core.report import render_json, render_text
from dbhealth.core.thresholds import load_thresholds
from dbhealth.engines.postgres import bloat, indexes, queries, replication
from dbhealth.engines.postgres.connection import UnsupportedServer, connect
from dbhealth.engines.postgres.runner import Check, run_checks

COULD_NOT_RUN = 3

CHECKS: dict[str, Check] = {
    "queries": queries.check,
    "indexes": indexes.check,
    "bloat": bloat.check,
    "replication": replication.check,
}

# A password with an unescaped @ / ? or # shifts the parts of a URL, and the
# error from libpq would then quote a piece of it as the host or port.
_CLEAR_URL = re.compile(r"postgres(ql)?://([^@/?#]*@)?[^@#]*")


@contextmanager
def _usage_errors_could_not_run():
    try:
        yield
    except click.UsageError as error:
        error.exit_code = COULD_NOT_RUN
        raise


class Commands(click.Group):
    """Wrong usage ends with 3; click's own 2 would read as CRITICAL."""

    def make_context(self, *args, **kwargs):
        with _usage_errors_could_not_run():
            return super().make_context(*args, **kwargs)

    def invoke(self, ctx):
        with _usage_errors_could_not_run():
            return super().invoke(ctx)


@click.group(cls=Commands)
def main() -> None:
    """Read-only health checks for databases."""


@main.group()
def check() -> None:
    """Check a database and report what needs attention.

    Exit codes: 0 nothing worse than INFO, 1 WARNING, 2 CRITICAL,
    3 the checks could not run.
    """


@check.command()
@click.option("--dsn", default="", help="Connection string, for example service=lab. "
              "Without it, the usual PG* variables apply.")
@click.option("--config", type=click.Path(path_type=Path), metavar="FILE",
              help="TOML file with thresholds.")
@click.option("--exact", metavar="SCHEMA.TABLE",
              help="Measure the bloat of this table, reading all of it, "
              "instead of estimating every table.")
@click.option("--timeout", type=click.IntRange(1, 86400), default=10, show_default=True,
              metavar="SECONDS", help="Longest time one statement may run.")
@click.option("--json", "as_json", is_flag=True, help="Print JSON instead of text.")
def postgres(dsn: str, config: Path | None, exact: str | None, timeout: int, as_json: bool) -> None:
    """Slow queries, unused indexes, table bloat and replication lag."""
    try:
        thresholds = load_thresholds(config)
    except OSError as error:
        _stop(f"cannot read {config}: {error.strerror}")
    except ValueError as error:
        _stop(str(error))

    checks = dict(CHECKS)
    if exact is not None:
        checks["bloat"] = partial(bloat.check_exact, table=exact)

    with _connect(dsn, timeout) as conn:
        findings = run_checks(conn, thresholds, checks)
        connection_lost = conn.closed
    if connection_lost:
        _stop("the connection was lost during the checks")

    click.echo(render_json(findings) if as_json else render_text(findings))
    sys.exit(exit_code(findings))


def _connect(dsn: str, timeout: int) -> psycopg.Connection:
    if dsn.startswith(("postgres://", "postgresql://")) and not _CLEAR_URL.fullmatch(dsn):
        _stop_malformed()
    try:
        return connect(dsn, timeout)
    except UnsupportedServer as error:
        _stop(str(error))
    except psycopg.ProgrammingError:
        # psycopg's own text can quote the connection string.
        _stop_malformed()
    except psycopg.Error as error:
        _stop(f"cannot connect: {error}")


def _stop_malformed() -> NoReturn:
    _stop("the connection string is not valid; in a URL, percent-encode special "
          "characters such as @ / ? # in the password")


def _stop(message: str) -> NoReturn:
    click.echo("Error: " + " ".join(message.split()), err=True)
    sys.exit(COULD_NOT_RUN)
