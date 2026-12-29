# DBHealth

A command-line tool that connects to a database, looks for common health
problems and reports them in plain language. It only reads: every session is
opened read-only, with a limit on how long a statement may run.

PostgreSQL 14 and later is supported today. Planned: Oracle, MySQL, SQL Server.

## What it checks

| Check | WARNING | CRITICAL |
|---|---|---|
| `queries`: slow queries, from `pg_stat_statements` | mean over 500 ms | mean over 5 s |
| `indexes`: indexes never scanned | 0 scans, over 10 MB | never |
| `bloat`: space a table occupies but does not need | over 30% and 100 MB | over 60% and 1 GB |
| `replication`: how far replicas are behind | over 30 s or 100 MB | over 300 s or 1 GB |

```
$ dbhealth check postgres --dsn service=lab
WARNING   queries      mean 659 ms over 10 calls: select count(*), pg_sleep($1) from orders where note like $2
          Look at its plan with EXPLAIN and typical values. EXPLAIN ANALYZE shows real times, but runs the statement.
WARNING   bloat        public.orders: ~51% estimated, 142.0 MB
          Check that autovacuum keeps up with this table. VACUUM FULL or pg_repack gives the space back; VACUUM FULL blocks the table while it runs.
WARNING   replication  replica1 is 9.2 s and 182.4 MB behind
          Look on the replica for paused replay, long queries that hold replay back, and slow disk or network.
```

A check that cannot run is listed as `SKIPPED` with the reason, and the others
still run.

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

The bloat estimate also needs to see column statistics, which PostgreSQL only
shows for tables the login can read:

```sql
GRANT pg_read_all_data TO dbhealth;  -- optional
```

This grant lets the login read **the data in every table**, not only
statistics. Without it the estimate is skipped, and everything else works,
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
```

Without `--dsn`, the usual `PGHOST`, `PGDATABASE`, `PGUSER` and similar
variables apply.

## Options

| Option | Meaning |
|---|---|
| `--dsn TEXT` | Connection string, for example `service=lab` |
| `--config FILE` | TOML file with thresholds |
| `--exact SCHEMA.TABLE` | Measure the bloat of one table instead of estimating all of them. It reads the whole table. Quote names when needed: `'sales."Order Items"'` |
| `--timeout SECONDS` | Longest time one statement may run (default 10) |
| `--json` | Print the findings as JSON |

## Thresholds

Put the ones you want to change in a TOML file. These are the defaults:

```toml
query_warning_ms = 500
query_critical_ms = 5000
query_min_calls = 10        # ignore statements called less often
query_limit = 10            # show at most this many
index_min_mb = 10
index_min_stats_days = 30   # with a shorter history, INFO instead of WARNING
bloat_warning_pct = 30
bloat_warning_mb = 100
bloat_critical_pct = 60
bloat_critical_mb = 1024
lag_warning_seconds = 30
lag_warning_mb = 100
lag_critical_seconds = 300
lag_critical_mb = 1024
```

## Exit codes

| Code | Meaning |
|---|---|
| 0 | Nothing worse than INFO. Skipped checks are still listed |
| 1 | At least one WARNING |
| 2 | At least one CRITICAL |
| 3 | The tool could not run, for example no connection or a wrong option |

## Good to know

- Each server counts only its own index scans. Before dropping an index, run the
  check on every replica too. PostgreSQL does not record when an index was
  created, so a new one can look unused for as long as statistics go back.
- The bloat estimate comes from statistics and is only as fresh as the last
  `ANALYZE`.
- A disconnected replica is not visible from the primary.
- Query text is shown as `pg_stat_statements` keeps it, cut to 200 characters.
  Values are normally replaced by `$1`, and passwords are hidden, but other
  values in commands such as `CREATE ROLE` can appear.

## Run the tests

The tests start their own temporary PostgreSQL servers, so they need the server
programs and the standard extensions (`postgresql` and `postgresql-contrib`),
and a user that is not root.

```
.venv/bin/pip install -e '.[dev]'
.venv/bin/pytest
```

The programs are found with `pg_config --bindir`; set `PG_BINDIR` to use others.
