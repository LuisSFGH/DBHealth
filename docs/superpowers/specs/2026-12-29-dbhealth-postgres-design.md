# DBHealth: PostgreSQL checks (stage 1)

Status: approved 2026-12-29

## Intent

DBHealth is a command-line tool that connects to a database, looks for common
health problems, and reports them in plain language. PostgreSQL comes first.
Oracle, MySQL and SQL Server follow only after PostgreSQL has completed all
four stages: checks, reliability, deployment, AI.

It is assumed to be a public portfolio project that also builds Python skills
and supplies material for The Data Alchemist.

## Goals

- `dbhealth check postgres --dsn service=lab` runs four checks and prints
  findings, most severe first.
- `--json` prints the same findings in a stable format that Grafana and the MCP
  server can reuse later.
- A check that cannot run is reported as SKIPPED with the reason. It never
  stops the other checks.

## Non-goals for stage 1

- Docker, GitHub Actions, Terraform, Grafana, MCP.
- Any engine other than PostgreSQL. No empty folders for them; the README lists
  them as planned.
- Fixing problems. The tool only reports.
- Inactive replication slots, wraparound risk and other further checks.

## What would make it a failure

- It changes anything in the database, or noticeably loads it.
- It recommends dropping an index that is needed.
- It prints passwords or writes them to a file.

## Constraints

- Python 3.11+, `psycopg` 3, `pytest`. Command line built with `click`.
- PostgreSQL 14 and later.
- Each check runs in a read-only transaction with a statement timeout (default 10 s)
  and a lock timeout (default 1 s).
- The documented login is a member of `pg_monitor`, not a superuser. The bloat
  estimate also needs `pg_read_all_data` (see Table bloat).
- Development and demos use lab databases only.

## Checks

Thresholds are defaults and can be changed in a TOML file.

| Check | Source | WARNING | CRITICAL |
|---|---|---|---|
| Slow queries | `pg_stat_statements` | mean over 500 ms | mean over 5 s |
| Unused indexes | `pg_stat_user_indexes` | 0 scans, over 10 MB | never |
| Table bloat | estimate from `pg_class` and `pg_stats` | over 30% and 100 MB | over 60% and 1 GB |
| Replication lag | `pg_stat_replication`, or replay status on a standby | over 30 s or 100 MB | over 300 s or 1 GB |

**Slow queries.** Ignores statements with fewer than 10 calls. Orders by total
time and shows the top 10. Query text is cut to 200 characters. If the extension
is missing or not preloaded, the check is SKIPPED with setup steps.

**Unused indexes.** Never reports primary key, unique, exclusion or invalid
indexes. Reports how long statistics have been collected. Under 30 days, or if
the reset date is unknown, the finding is INFO instead of WARNING. Every finding
says to check the replicas too, because each server counts its own scans.

**Table bloat.** The default is an estimate and is labelled as one. TOAST storage
is estimated separately, from its number of chunks and pages in `pg_class`.
`--exact schema.table` measures one table with `pgstattuple`, which reads the
whole table; it is SKIPPED if that extension is missing.

The estimate reads `pg_stats`, which only shows tables the login can read, so
`pg_monitor` alone sees nothing (confirmed on PostgreSQL 16). Without read access
the check is SKIPPED and names the grant. Because that grant exposes table data,
it is optional. `--exact` works with `pg_monitor` alone.

**Replication lag.** On a primary, reports each connected replica by time and
bytes. On a standby, reports its own lag, and treats a standby that has replayed
everything it received as caught up, so an idle primary does not raise a false
alarm. With no replicas connected, says so as INFO. A disconnected replica is
not visible to this check, and the output says that.

Time lag seen from the primary can stay low while a replica is stuck: with replay
paused, PostgreSQL 16 still reported 0.16 s while 27 MB waited. Either limit,
time or bytes, is therefore enough to raise a finding.

## Output

```
CRITICAL  replication  replica1 is 412s behind
WARNING   indexes      orders_old_idx: 0 scans in 41 days, 2.1 GB
WARNING   bloat        orders: ~38% estimated, 1.4 GB
SKIPPED   queries      pg_stat_statements not installed
```

Each finding has: engine, check, severity, object, message, measured values,
and a suggested next step.

| Exit code | Meaning |
|---|---|
| 0 | Nothing worse than INFO (skipped checks are still listed) |
| 1 | At least one WARNING |
| 2 | At least one CRITICAL |
| 3 | The tool could not run, for example no connection |

## Structure

```
src/dbhealth/
  cli.py              command line
  core/               findings, thresholds, text and JSON reports
  engines/postgres/   connection, plus one module per check
tests/
```

A check takes a connection and thresholds, and returns a list of findings. The
core knows nothing about PostgreSQL.

## Testing

- Rules (thresholds, severity, exit codes) are tested without a database.
- Each check runs against a real temporary PostgreSQL server with a problem
  created on purpose: a slow query, an unused index, a bloated table, and a
  standby with replay paused.
- One test confirms that the tool's session refuses writes.

## Approaches considered

1. **One tool with a module per engine (chosen).** Reports, tests, packaging and
   the MCP server are built once. Costs a little structure up front.
2. **Four separate programs in one repo.** Simpler to start, but the shared
   parts would be written four times.
3. **A folder of SQL scripts.** Quickest, but gives nothing to test, deploy or
   expose to Claude.

## Calls made while writing this

- All thresholds above.
- PostgreSQL 14 as the oldest supported version.
- Unused indexes are never CRITICAL: they waste space but are not an emergency.
- `click` for the command line and TOML for settings.
