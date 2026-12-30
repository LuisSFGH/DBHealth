"""The `dbhealth` command."""

import os
import re
import sys
from datetime import datetime, timezone
from time import monotonic
from contextlib import contextmanager
from functools import partial
from pathlib import Path
from typing import NoReturn

import click
import psycopg

from dbhealth.core.findings import exit_code
from dbhealth.core.report import EXCLUDED, printable, render_json, render_text
from dbhealth.core.thresholds import load_thresholds
from dbhealth.engines.postgres import bloat, indexes, queries, replication, slots
from dbhealth.engines.postgres.connection import ReadOnlyConnection, UnsupportedServer, connect
from dbhealth.engines.postgres.runner import Check, run_checks

COULD_NOT_RUN = 3

CHECKS: dict[str, Check] = {
    "queries": queries.check,
    "indexes": indexes.check,
    "bloat": bloat.check,
    "replication": replication.check,
    "slots": slots.check,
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
    """Wrong usage and crashes end with 3.

    click's own 2 would read as CRITICAL, and Python's 1 as WARNING.
    """

    def make_context(self, *args, **kwargs):
        with _usage_errors_could_not_run():
            return super().make_context(*args, **kwargs)

    def invoke(self, ctx):
        try:
            with _usage_errors_could_not_run():
                return super().invoke(ctx)
        except (click.ClickException, click.exceptions.Exit, click.Abort):
            raise
        except KeyboardInterrupt:
            _stop("interrupted")
        except Exception as error:
            _stop(f"unexpected {type(error).__name__}: {error}")


@click.group(cls=Commands)
def main() -> None:
    """Read-only health checks for databases."""


@main.group()
def check() -> None:
    """Check a database and report what needs attention.

    Exit codes: 0 nothing worse than INFO, 1 WARNING, 2 CRITICAL,
    3 the checks could not run, 4 incomplete (unless WARNING/CRITICAL).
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
@click.option("--connect-timeout", type=click.IntRange(2, 86400), default=5,
              show_default=True, metavar="SECONDS", help="Connection timeout per host.")
@click.option("--lock-timeout", type=click.IntRange(1, 86400), default=1,
              show_default=True, metavar="SECONDS", help="Longest time to wait for a lock.")
@click.option("--show-query-text", is_flag=True,
              help="Include best-effort scrubbed SQL text; may reveal sensitive information.")
@click.option("--expected-replica", "expected_replicas", multiple=True,
              help="Expected application_name on a primary; repeat for each replica.")
@click.option("--skip", multiple=True, type=click.Choice(list(CHECKS)), metavar="CHECK",
              help=f"Leave out a check ({', '.join(CHECKS)}) without making the "
              "report incomplete; repeat for more.")
@click.option("--json", "as_json", is_flag=True, help="Print JSON instead of text.")
def postgres(dsn: str, config: Path | None, exact: str | None, timeout: int,
             connect_timeout: int, lock_timeout: int, show_query_text: bool,
             expected_replicas: tuple[str, ...], skip: tuple[str, ...], as_json: bool) -> None:
    """Slow queries, unused indexes, table bloat, replication lag and replication slots."""
    for name, option, given in [
        ("bloat", "--exact", exact is not None),
        ("queries", "--show-query-text", show_query_text),
        ("replication", "--expected-replica", bool(expected_replicas)),
    ]:
        if name in skip and given:
            raise click.UsageError(f"{option} needs the check that --skip {name} leaves out")
    if set(skip) == set(CHECKS):
        raise click.UsageError("--skip leaves out every check")
    try:
        thresholds = load_thresholds(config)
    except OSError as error:
        _stop(f"cannot read {config}: {error.strerror}")
    except ValueError as error:
        _stop(str(error))

    checks = dict(CHECKS)
    if show_query_text:
        click.echo("Warning: query text may contain sensitive information; protect the report.", err=True)
        checks["queries"] = partial(checks["queries"], show_query_text=True)
    if expected_replicas:
        checks["replication"] = partial(checks["replication"], expected_replicas=expected_replicas)
    if exact is not None:
        checks["bloat"] = partial(bloat.check_exact, table=exact)

    checks = {name: check for name, check in checks.items() if name not in skip}

    started = datetime.now(timezone.utc)
    start_time = monotonic()
    coverage = {name: EXCLUDED for name in CHECKS if name in skip}
    with _connect(dsn, timeout, connect_timeout, lock_timeout) as conn:
        try:
            with conn.read_only_transaction():
                role = "standby" if conn.execute(
                    "select pg_is_in_recovery() as standby"
                ).fetchone()["standby"] else "primary"
        except psycopg.Error:
            role = "unknown"
        context = {
            "engine": "postgres",
            "database": conn.info.dbname,
            "host": conn.info.host,
            "port": conn.info.port,
            "server_version": conn.info.server_version,
            "server_role": role,
            "timestamp_utc": started.isoformat(),
        }
        findings = run_checks(conn, thresholds, checks, coverage=coverage)
        connection_lost = conn.closed
    if connection_lost:
        _stop("the connection was lost during the checks")
    context["execution_duration_ms"] = round((monotonic() - start_time) * 1000)
    _print_report(render_json(findings, context=context, coverage=coverage)
                  if as_json else render_text(findings, coverage))
    sys.exit(exit_code(findings))


def _print_report(report: str) -> None:
    try:
        click.echo(report)
    except OSError as error:
        # Python writes what is still buffered when it ends, and failing again
        # there would replace the exit code with 120.
        os.dup2(os.open(os.devnull, os.O_WRONLY), sys.stdout.fileno())
        _stop(f"cannot write the report: {error.strerror}")


def _connect(dsn: str, timeout: int, connect_timeout: int, lock_timeout: int) -> ReadOnlyConnection:
    if dsn.startswith(("postgres://", "postgresql://")) and not _CLEAR_URL.fullmatch(dsn):
        _stop_malformed()
    try:
        return connect(dsn, timeout, connect_timeout, lock_timeout)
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
    click.echo("Error: " + printable(" ".join(message.split())), err=True)
    sys.exit(COULD_NOT_RUN)
