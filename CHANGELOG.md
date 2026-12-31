# Changelog

Notable changes are documented here. Each version lists the changes that scripts and other consumers of its output need to know about under Compatibility.

## Unreleased

### Added

- `dbhealth check oracle`: slow SQL, unused index candidates, full tablespaces and a full recovery area. It is tested on Oracle AI Database 26ai Free and reads no view that needs the Diagnostics or Tuning Pack. Install it with the `oracle` extra; see `docs/oracle.md`.
- Settings `tablespace_warning_pct`, `tablespace_critical_pct`, `recovery_warning_pct` and `recovery_critical_pct`, for Oracle only.

### Fixed

- Prioritize critical Oracle SQL before applying the configured query limit.
- Preserve mixed-user and unknown-ownership SQL statistics, label aggregated database time and expose parallel execution metadata.
- Mark unavailable or ambiguous recovery area measurements incomplete rather than healthy.
- Quote the canonical Oracle session account in generated privilege recommendations.

### Changed

- Clarify Oracle per-round-trip timeouts and single-instance RAC scope; include instance identity in JSON context.
- The README lists what is monitored for each engine. PostgreSQL setup, options and notes moved to `docs/postgres.md`.

### Compatibility

- Nothing changes for PostgreSQL. JSON reports from Oracle use the same version 2 format, with `oracle` as the engine and their own four checks. Oracle JSON adds cursor scope, parallel timing and instance context fields; missing recovery area visibility can now return exit code 4 (unless a higher-priority finding exists).

## 0.3.0 — 2026-12-29

### Added

- `--skip CHECK` leaves out a check without making the assessment incomplete, for example `--skip bloat` for a login that has only `pg_monitor`. JSON reports list it as `excluded` and count it in `checks_excluded`, not in `checks_total`.
- New `slots` check for replication slots. It reports how much WAL each one holds back, using the `lag_*_mb` thresholds, and warns about slots that lost or are about to lose WAL. A slot that is not in use is listed as INFO below the thresholds. JSON reports now contain five checks.
- Slow query findings say since when the calls were counted (`stats_since` in JSON) and give the command that resets the statistics of that one query, so that a query already fixed can be cleared.
- The bloat check covers TOAST storage, where PostgreSQL keeps large values. The estimate needs no SELECT privilege and is a lower limit. `--exact` measures it too, as a second finding. Bloat findings say which part they describe (`storage` in JSON: `main` or `toast`).

### Fixed

- A statement with invalid characters in any database of the server no longer stops the slow query check, unless `--show-query-text` is used. Query texts are now not read at all by default.
- One index locked by another session no longer hides the results for all other indexes. Its size then comes from the last VACUUM or ANALYZE. Checks that do stop at a lock say so and name `--lock-timeout`.
- Tables with very large rows are no longer reported as bloated because a page has no room for one more row, both in the estimate and with `--exact`.
- `--show-query-text` no longer shows values that follow a string ending in a backslash, a quoted name containing a quote, or a nested comment. Where the end of a value is unclear, the rest of the statement is hidden.
- The slow query check says how to update a `pg_stat_statements` extension older than 1.9, which upgraded servers can still have, instead of failing on a missing column.
- Read-only mode, search path and timeouts now last for one transaction per check. Before, they stayed on the server connection and reached other applications behind a pooler in transaction mode, such as PgBouncer.
- Bloat estimates count the alignment padding between columns. Tables with, for example, alternating boolean and bigint columns were reported as bloated right after loading.
- Unexpected errors, interruptions and reports that cannot be written end with exit code 3. Before, they ended with 1, which reads as WARNING.
- Tables with row-level security that applies to the login are reported as such. Before, the advice was to run ANALYZE, which does not help.
- Line breaks and other control characters in names are shown as escapes in the text report, so a name cannot imitate a finding.
- `index_min_stats_days` had no visible effect in the text report. Unused index candidates now say when the statistics are younger than that. They stay INFO.

### Changed

- CI tests PostgreSQL 14 to 18.

### Compatibility

- Exit codes can change without any change in the database: replication slots and TOAST storage can add WARNING or CRITICAL, and healthy tables no longer reported as bloated can remove them.
- Bloat estimates are not comparable with those of earlier versions.
- JSON reports stay at version 2, with a fifth check (`slots`) and new fields. A table can have two bloat findings with the same `object`; `storage` tells them apart.
- `--exact` also reads the TOAST storage of the table and can take much longer.
- Message texts changed. Scripts should use the JSON fields instead.

## 0.2.0 — 2026-12-29

### Added

- Incomplete-assessment exit code 4 and per-check coverage.
- JSON report version 2 with assessment status, completeness, context, summary counts and execution duration.
- Configurable connection and lock timeouts; expected-replica detection on primaries.
- Regression tests and GitHub Actions CI for Python 3.11–3.13 with PostgreSQL 16, plus a dependency audit.

### Changed

- Query text is excluded by default and must be requested with `--show-query-text`. Opt-in scrubbing is best-effort.
- Critical queries are prioritized before report limits.
- Unused indexes are reported as INFO-level candidates; database-wide statistics age is not proof of individual index observation history.
- Replication reporting distinguishes recent replay latency, WAL backlog, replay age and unknown or disconnected status.
- Exact bloat results separate dead tuples, raw free space and fillfactor-adjusted estimated excess free space. Incomplete column statistics no longer produce an estimate.
- Threshold configuration rejects invalid types, non-finite values, out-of-range percentages and inconsistent warning/critical ordering.
- Sessions use a restricted catalog search path. Exact table names must be schema-qualified.

### Compatibility

Consumers of JSON version 1 and scripts relying on the previous exit code, query text default, index severity or standby latency behavior must update their assumptions.

## 0.1.0 — 2026-12-29

- Initial PostgreSQL health checks for slow queries, unused indexes, table bloat and replication.
- Read-only sessions, statement and lock timeouts, configurable thresholds, text/JSON output and PostgreSQL integration fixtures.
