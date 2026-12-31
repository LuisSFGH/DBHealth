# DBHealth

[![DBHealth tests](https://github.com/LuisSFGH/DBHealth/actions/workflows/tests.yml/badge.svg)](https://github.com/LuisSFGH/DBHealth/actions/workflows/tests.yml)
[![Python 3.11+](https://img.shields.io/badge/python-3.11%2B-blue)](https://www.python.org/)
[![License: MIT](https://img.shields.io/badge/license-MIT-green)](LICENSE)

**Read-only health checks for PostgreSQL and Oracle, for database administrators, data engineers, SREs and platform engineers.**

DBHealth is an open-source Python command-line tool. It connects to one database, looks for common performance problems, operational risks and maintenance candidates, and reports them in plain language, most severe first. Every finding has a severity, the measurements behind it and a suggested next step.

Run it by hand while troubleshooting, or on a schedule: exit codes and versioned JSON make the result easy to use in scripts. Each run is a snapshot. DBHealth does not watch a database continuously, and it never changes or repairs anything.

## What it monitors

### PostgreSQL

`dbhealth check postgres`, for PostgreSQL 14 to 18. Details and setup: [PostgreSQL checks](docs/postgres.md).

| Check | What it looks for |
|---|---|
| `queries` | Queries that are slow on average |
| `indexes` | Indexes without recorded scans, as candidates to look into |
| `bloat` | Tables, and their TOAST storage for large values, that take up much more space than their data needs |
| `replication` | Replicas that are behind or missing, or a standby that is slow to replay what it received |
| `slots` | Replication slots that hold back WAL and can fill the disk, or that lost WAL their replica needs |

### Oracle

`dbhealth check oracle`, tested on Oracle AI Database 26ai Free. Details and setup: [Oracle checks](docs/oracle.md). It reads no view that needs the Diagnostics or Tuning Pack.

| Check | What it looks for |
|---|---|
| `queries` | SQL still in memory that is slow on average |
| `indexes` | Indexes without recorded use, as candidates to look into |
| `tablespaces` | Tablespaces close to the largest size they may grow to |
| `recovery` | A recovery area that is filling up, which can stop the database |

### Not monitored yet

Neither engine covers blocking sessions or backups. PostgreSQL wraparound risk, Oracle Data Guard and Oracle table bloat are not covered either. See the [roadmap](#roadmap).

## Compatibility

| Platform | Status |
|---|---|
| PostgreSQL | 14 and later; CI tests 14, 15, 16, 17 and 18 |
| Oracle | CI tests Oracle AI Database 26ai Free; 19c and 21c are accepted but not tested |
| MySQL | Planned, not implemented |
| SQL Server | Planned, not implemented |

Python 3.11 or later is required; CI tests Python 3.11, 3.12 and 3.13.

## Quick start

```
git clone https://github.com/LuisSFGH/DBHealth.git
cd DBHealth
python3 -m venv .venv
.venv/bin/pip install .               # PostgreSQL
.venv/bin/pip install ".[oracle]"     # PostgreSQL and Oracle
```

Create a login for DBHealth, as described for [PostgreSQL](docs/postgres.md#create-the-login) or [Oracle](docs/oracle.md#create-the-login). Then:

```
.venv/bin/dbhealth check postgres --dsn service=lab
.venv/bin/dbhealth check oracle --dsn dbhost/FREEPDB1 --user dbhealth
```

```
WARNING   bloat        public.orders: ~51% estimated, 142.0 MB
          Check that autovacuum keeps up with this table. VACUUM FULL or pg_repack gives the space back; VACUUM FULL blocks the table while it runs.
Checks completed: 5/5.
```

A check that cannot run is listed as `SKIPPED` with the reason, and the others still run. An incomplete assessment is distinct from a healthy result. To leave a check out on purpose, use `--skip CHECK`.

## Safety

- Checks run in read-only transactions with time limits, using a dedicated login with few privileges. PostgreSQL uses statement timeouts; Oracle uses per-round-trip timeouts. Neither is a whole-assessment deadline.
- They still use database resources. `--exact` for PostgreSQL reads a whole table.
- Query text is left out of reports. `--show-query-text` for PostgreSQL adds it with best-effort scrubbing, which is not a security guarantee.
- Reports contain server names, object names and query IDs. Do not publish them.
- Findings are observations, not instructions to run automatically. Consider the effect of a suggested step first.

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

## Testing and CI

[GitHub Actions](https://github.com/LuisSFGH/DBHealth/actions/workflows/tests.yml) runs the tests against real databases: PostgreSQL 14 to 18 and Oracle AI Database Free. It also audits the dependencies. To run them yourself, see the [PostgreSQL](docs/postgres.md#run-the-tests) and [Oracle](docs/oracle.md#run-the-tests) pages.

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
