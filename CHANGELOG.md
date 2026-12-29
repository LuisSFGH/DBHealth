# Changelog

Notable changes are documented here. Version 0.2.0 introduces intentional compatibility changes for automation consumers.

## Unreleased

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
