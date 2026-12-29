# DBHealth

A command-line tool that connects to a database, looks for common health
problems and reports them in plain language. It only reads: every session is
opened read-only, with a limit on how long a statement may run.

PostgreSQL 14 and later is supported today. Planned: Oracle, MySQL, SQL Server.

## What it checks

| Check | WARNING | CRITICAL |
|---|---|---|
| `queries`: slow queries, from `pg_stat_statements` | mean over 500 ms | mean over 5 s |
| `indexes`: unused index candidates | never (INFO candidates only) | never |
| `bloat`: space a table occupies but does not need | over 30% and 100 MB | over 60% and 1 GB |
| `replication`: primary recent replay latency or WAL backlog; standby local backlog | over 30 s or 100 MB | over 300 s or 1 GB |

```
$ dbhealth check postgres --dsn service=lab
WARNING   queries      mean 659 ms over 10 calls: query 345678901
          Look at its plan with EXPLAIN and typical values. EXPLAIN ANALYZE shows real times, but runs the statement.
WARNING   bloat        public.orders: ~51% estimated, 142.0 MB
          Check that autovacuum keeps up with this table. VACUUM FULL or pg_repack gives the space back; VACUUM FULL blocks the table while it runs.
WARNING   replication  replica1 (streaming): 9.2 s recent replay latency and 182.4 MB WAL backlog/latency
          Look on the replica for paused replay, long queries that hold replay back, and slow disk or network.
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

## Create the login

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
statistics. Without sufficient SELECT privileges or complete statistics, the applicable table estimates are skipped and the assessment is marked incomplete. Other checks still run,
including `--exact`.

Two checks use extensions that ship with PostgreSQL:

- `queries` needs `pg_stat_statements` in `shared_preload_libraries`, a restart,
  and `CREATE EXTENSION pg_stat_statements` in the database.
- `--exact` needs `CREATE EXTENSION pgstattuple` in the database.

## Connect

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

Without `--dsn`, the usual `PGHOST`, `PGDATABASE`, `PGUSER` and similar
variables apply.

## Options

| Option | Meaning |
|---|---|
| `--dsn TEXT` | Connection string, for example `service=lab` |
| `--config FILE` | TOML file with thresholds |
| `--exact SCHEMA.TABLE` | Measure the bloat of one table instead of estimating all of them. It reads the whole table. Quote names when needed: `'sales."Order Items"'` |
| `--timeout SECONDS` | Longest time one statement may run (default 10) |
| `--connect-timeout SECONDS` | Initial connection timeout per host (default 5, minimum 2) |
| `--lock-timeout SECONDS` | Longest time to wait for a lock (default 1) |
| `--show-query-text` | Opt in to best-effort scrubbed SQL text; may still reveal sensitive information |
| `--expected-replica NAME` | Expected primary-side application name; repeat to report missing replicas |
| `--json` | Print the findings as JSON |

## Thresholds

Put the ones you want to change in a TOML file. These are the defaults:

```toml
query_warning_ms = 500
query_critical_ms = 5000
query_min_calls = 10        # ignore statements called less often
query_limit = 10            # maximum displayed queries; critical first (minimum 1)
index_min_mb = 10
index_min_stats_days = 30   # desired observation period; snapshot findings remain INFO
bloat_warning_pct = 30
bloat_warning_mb = 100
bloat_critical_pct = 60
bloat_critical_mb = 1024
lag_warning_seconds = 30
lag_warning_mb = 100
lag_critical_seconds = 300
lag_critical_mb = 1024
```

Settings must be finite and nonnegative, with integer counts, percentages
between 0 and 100, and warning thresholds no higher than their critical
counterparts.

## Exit codes

| Code | Meaning |
|---|---|
| 0 | Completed assessment without warning or critical findings |
| 1 | At least one WARNING |
| 2 | At least one CRITICAL |
| 3 | The tool could not run, for example no connection or a wrong option |
| 4 | Incomplete assessment without warning or critical findings |

WARNING and CRITICAL take precedence over incomplete status. Text reports
indicate incomplete coverage; JSON version 2 exposes status, per-check coverage,
summary counts, assessment completeness, and connection/execution context.
Version 1 consumers must update their schema expectations.

## Good to know

- Index statistics are snapshots, not proof of an index's age or uselessness.
  The database-wide reset time does not reveal when an individual counter was
  reset or when an index was created. Candidates are INFO until independent
  historical observations establish adequate coverage. Check all replicas
  before dropping an index. DBHealth does not persist index observation history.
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
- Query text is excluded from reports and not requested from pg_stat_statements
  by default. `--show-query-text` uses best-effort scrubbing, not a security
  guarantee; SQL identifiers, values and comments may still contain sensitive
  information. Do not publish or centrally retain such reports without suitable
  access controls. Query IDs and numeric performance data are available without it.
- Reports are read-only observations, not instructions to run maintenance
  automatically. Review operational impacts and privileges first.

## Run the tests

The tests start their own temporary PostgreSQL servers, so they need the server
programs and the standard extensions (`postgresql` and `postgresql-contrib`),
and a user that is not root.

```
.venv/bin/pip install -e '.[dev]'
.venv/bin/pytest
```

The programs are found with `pg_config --bindir`; set `PG_BINDIR` to use others.
