# PostgreSQL checks

`dbhealth check postgres` works with PostgreSQL 14 and later, and is tested on
PostgreSQL 14, 15, 16, 17 and 18.

| Check | WARNING | CRITICAL |
|---|---|---|
| `queries`: slow queries, from `pg_stat_statements` | mean over 500 ms | mean over 5 s |
| `indexes`: indexes without recorded scans, from `pg_stat_user_indexes` | never (INFO candidates only) | never |
| `bloat`: free or dead space in a table, and in its TOAST storage | over 30% and 100 MB | over 60% and 1 GB |
| `replication` on a primary: how far each connected replica is behind | over 30 s or 100 MB, or an expected replica is missing | over 300 s or 1 GB |
| `replication` on a standby: received WAL that is waiting to be replayed | over 100 MB | over 1 GB |
| `slots`: WAL held back by a replication slot | over 100 MB, or the slot lost or is about to lose WAL | over 1 GB |

The limits are defaults; see [thresholds](../README.md#thresholds).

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

## Install

After [cloning the project](../README.md#quick-start):

```
.venv/bin/pip install .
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

Each check runs in its own read-only transaction, and its settings end with it. DBHealth can therefore connect through a pooler in session or transaction mode, but not in statement mode.

Without `--dsn`, the usual `PGHOST`, `PGDATABASE`, `PGUSER` and similar
variables apply.

| Option | Meaning |
|---|---|
| `--dsn TEXT` | Connection string, for example `service=lab` |
| `--config FILE` | TOML file with [thresholds](../README.md#thresholds) |
| `--exact SCHEMA.TABLE` | Measure the bloat of one table and its TOAST storage instead of estimating all tables. It reads all of both, so large ones may need a longer `--timeout`. Quote names when needed: `'sales."Order Items"'` |
| `--timeout SECONDS` | Longest time one statement may run (default 10) |
| `--connect-timeout SECONDS` | Initial connection timeout per host (default 5, minimum 2) |
| `--lock-timeout SECONDS` | Longest time to wait for a lock (default 1) |
| `--show-query-text` | Opt in to best-effort scrubbed SQL text; may still reveal sensitive information |
| `--expected-replica NAME` | Expected primary-side application name; repeat to report missing replicas |
| `--skip CHECK` | Leave out `queries`, `indexes`, `bloat`, `replication` or `slots` on purpose, without making the assessment incomplete; repeat for more |
| `--json` | Print the findings as JSON |

Exit codes and JSON reports work the same for every engine; see
[exit codes](../README.md#exit-codes) and [JSON reports](../README.md#json-reports).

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
- **Not covered:** blocking sessions, long-running transactions, transaction ID
  wraparound, vacuum effectiveness and backups.

## Run the tests

The tests start their own temporary PostgreSQL servers, so they need the server
programs and the standard extensions (`postgresql` and `postgresql-contrib`),
and a user that is not root.

```
.venv/bin/pip install -e '.[dev]'
.venv/bin/pytest
```

The programs are found with `pg_config --bindir`; set `PG_BINDIR` to use others.
