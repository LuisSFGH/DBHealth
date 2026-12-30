# DBHealth: Oracle checks, version 1

Status: approved 2026-12-30 (scope, checks, login and Oracle 26ai as the tested version).
Supersedes the order in the PostgreSQL design, which placed Oracle after all four
PostgreSQL stages.

## Intent

`dbhealth check oracle` gives DBAs who run both databases the same findings, JSON and
exit codes as `dbhealth check postgres`.

## Goals

- Four checks: `queries`, `indexes`, `tablespaces`, `recovery`.
- Works with a dedicated login that can read a short, documented list of views.
- Installs without an Oracle client, and only when asked for (`dbhealth[oracle]`).

## Non-goals

- Data Guard lag: Oracle AI Database Free, the edition used for tests, is not expected
  to offer it, and nothing is shipped here without a live test.
- Table bloat, query text in reports, and running the checks across all containers.

## What would make it a failure

- It reads a view that needs the Diagnostics or Tuning Pack licence.
- It presents an index that is needed as safe to drop.
- It changes anything, prints a password, or calls a missing measurement healthy.

## Approaches

1. **A second engine package with its own runner, sharing the core (chosen).** Drivers,
   errors and transactions differ too much for a common runner of this size.
2. **An abstract engine interface for both.** Tidier on paper, but it would be designed
   from one and a half examples and would touch working PostgreSQL code.
3. **A separate tool.** Reports, thresholds and exit codes would be written twice.

## Checks

| Check | Source | WARNING | CRITICAL |
|---|---|---|---|
| `queries` | `V$SQLSTATS` | mean over 500 ms | mean over 5 s |
| `indexes` | `DBA_INDEX_USAGE` | never | never |
| `tablespaces` | `DBA_TABLESPACE_USAGE_METRICS` | over 85% of the maximum size | over 97% |
| `recovery` | `V$RECOVERY_FILE_DEST` | over 85%, without reclaimable space | over 97% |

## Calls made while writing this

- 85% and 97% follow the defaults of Oracle's own tablespace alerts.
- Undo and temporary tablespaces are left out: they reuse their space, so a full one is
  normal. Read-only and offline ones cannot grow and are left out too.
- SQL parsed by Oracle's own accounts is left out of `queries`.
- An index that supports a foreign key is never listed: without it, changes to the
  parent table can lock the child table. Unique indexes are never listed either.
- Index usage is sampled by default, so every finding stays INFO and says so.
- Oracle versions before 19 are refused. 19 and 21 are allowed but called untested.
- The password comes from `DBHEALTH_ORACLE_PASSWORD` or a prompt.

## Testing

- Rules and command line: without a database, in every CI job.
- Checks: against Oracle AI Database Free in GitHub Actions, with the documented login.
- One test compares every view named in a query with an explicit list of allowed views.
