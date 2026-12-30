# DBHealth

[![DBHealth tests](https://github.com/LuisSFGH/DBHealth/actions/workflows/tests.yml/badge.svg)](https://github.com/LuisSFGH/DBHealth/actions/workflows/tests.yml)
[![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-blue)](https://www.python.org/)
[![License: MIT](https://img.shields.io/badge/license-MIT-green)](LICENSE)

**Read-only database health assessments for database administrators, data engineers, SREs and platform engineers.**

DBHealth is an open-source Python command-line tool for identifying database performance problems, operational risks and maintenance candidates. It checks PostgreSQL and Oracle, and separates database-specific checks from common reporting, severity and configuration logic so that further engines can follow.

Each finding includes a severity, relevant measurements and suggested next steps. Use DBHealth for on-demand troubleshooting, scheduled assessments and integration with automation workflows.

DBHealth does not automatically perform maintenance or replace continuous monitoring. Read-only checks still consume database resources; exact bloat measurements can scan an entire table.

## Features

For PostgreSQL, unless noted:

- Slow-query detection with critical findings prioritized before the report limit.
- Unused-index candidates based on observed scan counters, not automatic recommendations to drop indexes.
- Statistics-based bloat estimates and optional fillfactor-adjusted measurements of a named table.
- Primary and standby replication assessment, WAL backlog and detection of explicitly expected replicas that are not connected.
- Replication slots that hold back WAL, including slots whose replica or subscriber is gone.
- For Oracle: slow SQL, unused-index candidates, full tablespaces and a full recovery area, without views that need the Diagnostics Pack. See [Oracle checks](docs/oracle.md).
- Configurable warning and critical thresholds; missing measurements are distinguished from healthy results.
- Human-readable output and versioned JSON with execution context, severity and check coverage.
- Read-only transactions, connection/statement/lock timeouts and query text excluded by default.
- Dedicated monitoring account guidance, regression tests, GitHub Actions CI and dependency auditing.

## Compatibility

| Platform | Status |
|---|---|
| PostgreSQL 14+ | Implemented; CI tests PostgreSQL 14, 15, 16, 17 and 18 |
| Oracle | [Four checks](docs/oracle.md); CI tests Oracle AI Database 26ai Free. 19c and 21c are accepted but not tested |
| MySQL | Planned, not implemented |
| SQL Server | Planned, not implemented |

Python 3.11 or later is required; CI tests Python 3.11, 3.12 and 3.13.

## What it checks

This section and the setup below are about PostgreSQL. For Oracle, see [Oracle checks](docs/oracle.md).

| Check | WARNING | CRITICAL |
|---|---|---|
| `queries`: slow queries, from `pg_stat_statements` | mean over 500 ms | mean over 5 s |
| `indexes`: unused index candidates | never (INFO candidates only) | never |
| `bloat`: estimated excess space in a table | over 30% and 100 MB | over 60% and 1 GB |
| `replication`: primary recent replay latency or WAL backlog; standby local backlog | primary: over 30 s recent replay latency or 100 MB backlog; standby: over 100 MB local backlog | primary: over 300 s recent replay latency or 1 GB backlog; standby: over 1 GB local backlog |
| `slots`: WAL held back by a replication slot | over 100 MB, or the slot lost or is about to lose WAL | over 1 GB |

```
$ dbhealth check postgres --dsn service=lab
WARNING   queries      mean 659 ms over 10 calls since 2026-10-01: query 345678901
          Look at its plan with EXPLAIN and typical values. EXPLAIN ANALYZE shows real times, but runs the statement. If it is already fixed, a superuser can erase its statistics so that it is judged afresh: SELECT public.pg_stat_statements_reset(0, 16384, 345678901);
WARNING   bloat        public.orders: ~51% estimated, 142.0 MB
          Check that autovacuum keeps up with this table. VACUUM FULL or pg_repack gives the space back; VACUUM FULL blocks the table while it runs.
WARNING   replication  replica1 (streaming): 9.2 s recent replay latency and 182.4 MB WAL backlog/latency
          Look on the replica for paused replay, long queries that hold replay back, and slow disk or network.
WARNING   slots        slot old_replica (physical) is not in use and holds back 640.0 MB of WAL
          Reconnect its consumer, because the WAL it holds can fill the disk. If the consumer is gone for good, drop the slot: SELECT pg_drop_replication_slot('old_replica'); A consumer that returns after that must be rebuilt.
Checks completed: 5/5.
```

A check that cannot run is listed as `SKIPPED` with the reason, and the others
still run. An incomplete assessment is distinct from a healthy result.

## Install

Python 3.11 or later is needed.

```
git clone https://github.com/LuisSFGH/DBHealth.git
cd DBHealth
python3 -m venv .venv
.venv/bin/pip install .
.venv/bin/dbhealth check postgres --help
```

## Security and connection setup

Use a dedicated monitoring role, minimal grants, and certificate-verified TLS for remote production connections. The CLI sets read-only transactions and bounded connection, statement and lock timeouts. Query text is excluded from reports unless explicitly requested; opt-in scrubbing is not a security guarantee. Do not publish reports containing sensitive server or query information.

### Create the login

Use a login of its own, not a superuser:

```sql
CREATE ROLE dbhealth LOGIN;
GRANT pg_monitor TO dbhealth;
```

Set its password with `\password dbhealth` in `psql`.

The bloat estimate needs complete column statistics and table-level SELECT access.
Prefer granting SELECT only on the tables you want to assess, using the
appropriate schema USAGE privileges as needed. For example:

```sql
GRANT USAGE ON SCHEMA app TO dbhealth;
GRANT SELECT ON app.orders TO dbhealth;
```

Alternatively, broad access is available (not recommended for sensitive production databases):

```sql
GRANT pg_read_all_data TO dbhealth;  -- optional
```

This grant lets the login read **the data in every table**, not only
statistics. Tables with row-level security need the `BYPASSRLS` attribute as well, or `--exact`. Without sufficient SELECT privileges or complete statistics, the applicable table estimates are skipped and the assessment is marked incomplete. Other checks still run,
including `--exact`.

If the login should have only `pg_monitor`, leave the estimate out, so that exit
code 4 keeps its meaning in scheduled runs:

```bash
dbhealth check postgres --dsn service=lab --skip bloat
```

This also leaves out the TOAST estimate, which `pg_monitor` alone could provide.

Two checks use extensions that ship with PostgreSQL:

- `queries` needs `pg_stat_statements` in `shared_preload_libraries`, a restart,
  and `CREATE EXTENSION pg_stat_statements` in the database. After a server
  upgrade the extension can still be an old version; `queries` needs 1.9 or later,
  which `ALTER EXTENSION pg_stat_statements UPDATE` installs.
- `--exact` needs `CREATE EXTENSION pgstattuple` in the database.

### Connect

Keep the password out of `--dsn`, because other users of the machine can see
command lines and your shell saves them. Use a
[service file](https://www.postgresql.org/docs/current/libpq-pgservice.html)
with a [password file](https://www.postgresql.org/docs/current/libpq-pgpass.html)
(`~/.pgpass`, or the file named in `PGPASSFILE`):

```
# ~/.pg_service.conf
[lab]
host=db.example.com
dbname=app
user=dbhealth
sslmode=verify-full
sslrootcert=/path/to/trusted-ca.pem
```

For remote production connections, configure certificate verification using a trusted CA and matching server hostname. The CLI sets a trusted catalog search path rather than using application schemas; exact table names must be schema-qualified.

Each check runs in its own read-only transaction, and its settings end with it. DBHealth can therefore connect through a pooler in session or transaction mode, but not in statement mode.

Without `--dsn`, the usual `PGHOST`, `PGDATABASE`, `PGUSER` and similar
variables apply.

## Options

| Option | Meaning |
|---|---|
| `--dsn TEXT` | Connection string, for example `service=lab` |
| `--config FILE` | TOML file with thresholds |
| `--exact SCHEMA.TABLE` | Measure the bloat of one table and its TOAST storage instead of estimating all tables. It reads all of both, so large ones may need a longer `--timeout`. Quote names when needed: `'sales."Order Items"'` |
| `--timeout SECONDS` | Longest time one statement may run (default 10) |
| `--connect-timeout SECONDS` | Initial connection timeout per host (default 5, minimum 2) |
| `--lock-timeout SECONDS` | Longest time to wait for a lock (default 1) |
| `--show-query-text` | Opt in to best-effort scrubbed SQL text; may still reveal sensitive information |
| `--expected-replica NAME` | Expected primary-side application name; repeat to report missing replicas |
| `--skip CHECK` | Leave out `queries`, `indexes`, `bloat`, `replication` or `slots` on purpose, without making the assessment incomplete; repeat for more |
| `--json` | Print the findings as JSON |

## JSON reports

```bash
dbhealth check postgres --dsn service=lab --json
```

The following is an illustrative version 2 report, not live monitoring data. The report separates health severity from assessment completeness. Consumers should inspect both `status` and `assessment_complete`.

```json
{
  "version": 2,
  "context": {
    "engine": "postgres",
    "database": "app",
    "host": "db.example.com",
    "port": 5432,
    "server_version": 160000,
    "server_role": "primary",
    "timestamp_utc": "2026-12-29T20:00:00+00:00",
    "execution_duration_ms": 850
  },
  "status": "WARNING",
  "assessment_complete": true,
  "checks": {
    "queries": "completed",
    "indexes": "completed",
    "bloat": "completed",
    "replication": "completed",
    "slots": "completed"
  },
  "summary": {
    "checks_total": 5,
    "checks_completed": 5,
    "checks_partial": 0,
    "checks_skipped": 0,
    "checks_excluded": 0,
    "critical": 0,
    "warning": 1,
    "info": 1,
    "skipped": 0
  },
  "findings": [
    {
      "engine": "postgres",
      "check": "queries",
      "severity": "WARNING",
      "object": "345678901",
      "message": "mean 659 ms over 10 calls since 2026-10-01: query 345678901",
      "values": {
        "mean_ms": 659,
        "total_ms": 6590,
        "calls": 10,
        "stats_since": "2026-10-01T06:00:00+00:00"
      },
      "next_step": "Look at its plan with EXPLAIN and typical values. EXPLAIN ANALYZE shows real times, but runs the statement. If it is already fixed, a superuser can erase its statistics so that it is judged afresh: SELECT public.pg_stat_statements_reset(0, 16384, 345678901);"
    },
    {
      "engine": "postgres",
      "check": "replication",
      "severity": "INFO",
      "object": "",
      "message": "no replicas connected; expected topology is unknown",
      "values": {
        "connection_state": "unknown"
      },
      "next_step": ""
    }
  ]
}
```

## Thresholds

Put the ones you want to change in a TOML file. These are the defaults:

```toml
query_warning_ms = 500
query_critical_ms = 5000
query_min_calls = 10        # ignore statements called less often
query_limit = 10            # maximum displayed queries; critical first (minimum 1)
index_min_mb = 10
index_min_stats_days = 30   # younger statistics are called too early to judge; findings remain INFO
bloat_warning_pct = 30
bloat_warning_mb = 100
bloat_critical_pct = 60
bloat_critical_mb = 1024
lag_warning_seconds = 30
lag_warning_mb = 100
lag_critical_seconds = 300
lag_critical_mb = 1024

# Oracle only
tablespace_warning_pct = 85
tablespace_critical_pct = 97
recovery_warning_pct = 85
recovery_critical_pct = 97
```

The `query_*` and `index_*` settings apply to both databases, the `bloat_*` and
`lag_*` settings to PostgreSQL only.

Settings must be finite and nonnegative, with integer counts, percentages
between 0 and 100, and warning thresholds no higher than their critical
counterparts.

## Exit codes

| Code | Meaning |
|---|---|
| 0 | Completed assessment without warning or critical findings |
| 1 | At least one WARNING |
| 2 | At least one CRITICAL |
| 3 | The tool could not run or finish, for example no connection, a wrong option or a report that cannot be written |
| 4 | Incomplete assessment without warning or critical findings |

WARNING and CRITICAL take precedence over incomplete status. Text reports
indicate incomplete coverage; JSON version 2 exposes status, per-check coverage,
summary counts, assessment completeness, and connection/execution context.
Version 1 consumers must update their schema expectations.

## Good to know

- Slow query times are averages over every call since the statistics were last
  reset, and `pg_stat_statements` does not record when a query last ran. A query
  you have already fixed or removed is therefore reported until its statistics
  are reset. Each finding gives the date and the command that erases the history
  of that one query. DBHealth never runs it.
- Index statistics are snapshots, not proof of an index's age or uselessness.
  The database-wide reset time does not reveal when an individual counter was
  reset or when an index was created. Candidates are INFO until independent
  historical observations establish adequate coverage. Check all replicas
  before dropping an index. DBHealth does not persist index observation history.
- TOAST storage, where PostgreSQL keeps large values, is reported separately from
  its table. The estimate is a lower limit, so real bloat can be higher. It uses
  statistics that only plain VACUUM collects, and it works without SELECT
  privileges. Large TOAST storage without them is listed as not checked.
- Bloat estimates are approximate and rely on complete statistics and the last
  ANALYZE. The pgstattuple path reports dead tuples, raw free space, configured
  fillfactor, and an adjusted excess-free-space estimate; the adjustment is
  not an exact measurement of reclaimable disk space.
- On a primary, recent replay latency is distinct from WAL backlog. A zero
  backlog with streaming status is not alerted on solely because historical
  replay latency is high. Use repeated `--expected-replica NAME` options to
  detect missing replicas; otherwise only observed connections can be assessed.
- On a standby, the local receive/replay gap does not prove the upstream server
  is caught up. Last replay age is context, not a measurement of current lag.
  Missing upstream connectivity or unknown local backlog is incomplete.
- The `slots` check uses the `lag_warning_mb` and `lag_critical_mb` thresholds. It
  works with any login. Dropping a slot cannot be undone: a replica or subscriber
  that still needs it must be rebuilt. DBHealth never drops one. On PostgreSQL 17
  and later, copies of failover slots on a standby are not called unused.
- Query text is excluded from reports and not requested from pg_stat_statements
  by default. `--show-query-text` uses best-effort scrubbing, not a security
  guarantee; SQL identifiers, values and comments may still contain sensitive
  information. Do not publish or centrally retain such reports without suitable
  access controls. Query IDs and numeric performance data are available without it.
- Reports are read-only observations, not instructions to run maintenance
  automatically. Review operational impacts and privileges first.

## Testing and CI

[GitHub Actions](https://github.com/LuisSFGH/DBHealth/actions/workflows/tests.yml) runs the PostgreSQL integration suite against PostgreSQL 14 to 18 on Python 3.13, and against PostgreSQL 16 on Python 3.11 and 3.12 as well. The [Oracle tests](docs/oracle.md#run-the-tests) run against Oracle AI Database Free. A dependency audit covers both drivers.

### Run the tests locally

The tests start their own temporary PostgreSQL servers, so they need the server
programs and the standard extensions (`postgresql` and `postgresql-contrib`),
and a user that is not root.

```
.venv/bin/pip install -e '.[dev]'
.venv/bin/pytest
```

The programs are found with `pg_config --bindir`; set `PG_BINDIR` to use others.

## Roadmap

The following are directions for future development, not features available in the current release or committed delivery dates.

- Expand PostgreSQL checks for blocking sessions, long-running transactions, transaction ID wraparound and vacuum effectiveness.
- Add historical index observations, multi-server assessments and optional reporting integrations.
- Expand Oracle checks, for example for Data Guard and blocking sessions, and test Oracle 19c.
- Add database-specific engines for MySQL and SQL Server while retaining shared finding and report models.

Additional database platforms and exporters may be considered after the core framework is validated.

## Contributing

Contributions, bug reports and proposals are welcome. Read [CONTRIBUTING.md](CONTRIBUTING.md) for the development workflow, test requirements and reporting expectations.

See [CHANGELOG.md](CHANGELOG.md) for notable changes and compatibility notes.

## License

DBHealth is licensed under the [MIT License](LICENSE).
