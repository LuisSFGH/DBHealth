# DBHealth PostgreSQL Checks Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** `dbhealth check postgres` reports slow queries, unused indexes, table bloat and replication lag without changing the database.

**Architecture:** `core` holds findings, thresholds and reports and knows nothing about PostgreSQL. `engines/postgres` holds the connection, a runner, and one module per check. Each check separates its SQL from a pure `evaluate` function, so the rules can be tested without a server.

**Tech Stack:** Python 3.11+, psycopg 3, click, pytest, setuptools.

**Spec:** `docs/superpowers/specs/2026-12-29-dbhealth-postgres-design.md`

## Global Constraints

- PostgreSQL 14 and later. An older server is exit code 3.
- Every session is read-only: statement timeout 10 s, lock timeout 1 s.
- A check that cannot run gives one SKIPPED finding and never stops the others.
- Never print a password.
- Engine name in findings: `postgres`. Check names: `queries`, `indexes`, `bloat`, `replication`.
- Sizes: 1 MB = 1024 * 1024 bytes. "Over" means strictly greater than.
- Run tests as a non-root user; PostgreSQL refuses to start as root.

## Review Focus

1. A bad DSN or failed login: exit 3, one clear line, no password (Task 8).
2. One check times out: it is SKIPPED, the rest still report (Task 3).
3. Tables never analyzed (`reltuples = -1`): not reported as bloat, counted in one INFO (Task 6).
4. Names with capitals or spaces, such as `"Order Items"`: shown correctly and accepted by `--exact` (Task 6).
5. An empty, healthy database: says no problems were found, exit 0 (Task 8).

## Files

| File | Responsibility |
|---|---|
| `pyproject.toml`, `.gitignore` | Package, dependencies, `dbhealth` command |
| `src/dbhealth/core/findings.py` | `Severity`, `Finding`, sorting, exit code |
| `src/dbhealth/core/thresholds.py` | Defaults and TOML loading |
| `src/dbhealth/core/report.py` | Text and JSON output |
| `src/dbhealth/engines/postgres/connection.py` | Read-only connection |
| `src/dbhealth/engines/postgres/runner.py` | Runs checks, turns errors into SKIPPED |
| `src/dbhealth/engines/postgres/{queries,indexes,bloat,replication}.py` | One check each |
| `src/dbhealth/cli.py` | Command line |
| `tests/conftest.py` | Temporary primary and standby |

---

### Task 1: Findings and thresholds

**Files:** Create `pyproject.toml`, `.gitignore`, `src/dbhealth/__init__.py`, `core/__init__.py`, `core/findings.py`, `core/thresholds.py`; test `tests/test_findings.py`, `tests/test_thresholds.py`

**Interfaces — Produces:**
- `class Severity(str, Enum)`: `CRITICAL, WARNING, INFO, SKIPPED` (value equals name)
- `@dataclass(frozen=True) class Finding`: `engine: str, check: str, severity: Severity, object: str, message: str, values: dict, next_step: str`
- `sort_findings(findings: list[Finding]) -> list[Finding]`: in the enum order above, stable
- `exit_code(findings: list[Finding]) -> int`
- `@dataclass(frozen=True) class Thresholds` with the defaults tested below
- `load_thresholds(path: Path | None) -> Thresholds`; raises `ValueError` naming any unknown key

- [ ] **Step 1: Write the failing tests**

```python
def test_exit_codes():
    assert exit_code([]) == 0
    assert exit_code([f(INFO), f(SKIPPED)]) == 0
    assert exit_code([f(INFO), f(WARNING)]) == 1
    assert exit_code([f(WARNING), f(CRITICAL)]) == 2

def test_defaults():
    t = load_thresholds(None)
    assert (t.query_warning_ms, t.query_critical_ms) == (500, 5000)
    assert (t.query_min_calls, t.query_limit) == (10, 10)
    assert (t.index_min_mb, t.index_min_stats_days) == (10, 30)
    assert (t.bloat_warning_pct, t.bloat_warning_mb) == (30, 100)
    assert (t.bloat_critical_pct, t.bloat_critical_mb) == (60, 1024)
    assert (t.lag_warning_seconds, t.lag_warning_mb) == (30, 100)
    assert (t.lag_critical_seconds, t.lag_critical_mb) == (300, 1024)

def test_toml_overrides_one_value(tmp_path):  # file: query_warning_ms = 50
    assert t.query_warning_ms == 50 and t.query_critical_ms == 5000

def test_unknown_key_is_named(tmp_path):  # file: query_warn = 50
    with pytest.raises(ValueError, match="query_warn"): ...
```

- [ ] **Step 2:** Run `pytest tests/test_findings.py tests/test_thresholds.py`. Expected: import errors.
- [ ] **Step 3:** Implement. TOML keys are the field names at top level, read with `tomllib`. Dependencies: `psycopg[binary]>=3.1`, `click>=8`; dev extra: `pytest`.
- [ ] **Step 4:** Run again. Expected: PASS.
- [ ] **Step 5:** Commit: `Add findings, exit codes and thresholds`

### Task 2: Reports

**Files:** Create `src/dbhealth/core/report.py`; test `tests/test_report.py`

**Interfaces**
- Consumes: Task 1 types.
- Produces: `render_text(findings) -> str`, `render_json(findings) -> str`. Both sort.

- [ ] **Step 1: Write the failing tests**

```python
def test_text_is_sorted_and_aligned():
    lines = render_text([warning_on_indexes, critical_on_replication]).splitlines()
    assert lines[0].startswith("CRITICAL  replication  ")
    assert lines[1].startswith("WARNING   indexes      ")

def test_text_when_nothing_found():
    assert render_text([]) == "No problems found."

def test_json_shape():
    d = json.loads(render_json([warning]))
    assert d["version"] == 1
    assert set(d["findings"][0]) == {"engine", "check", "severity", "object",
                                     "message", "values", "next_step"}
```

- [ ] **Step 2:** Run `pytest tests/test_report.py`. Expected: import error.
- [ ] **Step 3:** Implement. Each finding is `severity`, `check`, `message` on one line, then the next step indented below it when not empty. With only INFO or SKIPPED findings, end with `No problems found in the checks that ran.` Adjust the first test to select finding lines.
- [ ] **Step 4:** Run again. Expected: PASS.
- [ ] **Step 5:** Commit: `Add text and JSON reports`

### Task 3: Connection, runner and test servers

**Files:** Create `engines/__init__.py`, `engines/postgres/__init__.py`, `connection.py`, `runner.py`, `tests/conftest.py`; test `tests/postgres/test_connection.py`, `tests/postgres/test_runner.py`

**Interfaces — Produces:**
- `connect(dsn: str, timeout_seconds: int = 10) -> psycopg.Connection`: autocommit, `dict_row`; raises `UnsupportedServer(Exception)` below version 14
- `Check = Callable[[psycopg.Connection, Thresholds], list[Finding]]`
- `class CheckSkipped(Exception)`: `reason: str, next_step: str`
- `run_checks(conn, thresholds, checks: dict[str, Check]) -> list[Finding]`
- Fixtures: `primary_dsn` and `standby_dsn` (superuser, session scope), `monitor_dsn` (primary, `pg_monitor` only), `admin` (writable connection to a new schema, dropped afterwards)

- [ ] **Step 1: Write the failing tests**

```python
def test_session_refuses_writes(primary_dsn):
    with connect(primary_dsn) as c, pytest.raises(psycopg.errors.ReadOnlySqlTransaction):
        c.execute("create table nope (i int)")

def test_timeouts_are_set(primary_dsn):
    # show statement_timeout -> "10s", show lock_timeout -> "1s"

def test_one_failure_does_not_stop_the_rest(primary_dsn):
    # statement timeout 1 s; checks: {"slow": runs pg_sleep(3), "ok": returns one INFO}
    assert [(x.check, x.severity) for x in result] == [("slow", SKIPPED), ("ok", INFO)]

def test_check_skipped_keeps_its_reason(primary_dsn):
    # a check raising CheckSkipped("missing", "install it")
    assert (x.message, x.next_step) == ("missing", "install it")
```

- [ ] **Step 2:** Run `pytest tests/postgres`. Expected: import errors.
- [ ] **Step 3:** Implement. Use `SET` after connecting, so options in the user's DSN survive. The runner catches `CheckSkipped` and `psycopg.Error`. The fixtures find binaries with `PG_BINDIR` or `pg_config --bindir`, use a socket in a temporary directory, preload `pg_stat_statements`, build the standby with `pg_basebackup -R -X stream`, and stop both servers at the end. As root, fail with "run the tests as a non-root user".
- [ ] **Step 4:** Run again. Expected: PASS, and no `postgres` process left over.
- [ ] **Step 5:** Commit: `Add read-only connection and check runner`

### Task 4: Slow queries

**Files:** Create `engines/postgres/queries.py`; test `tests/postgres/test_queries.py`

**Interfaces**
- Consumes: `Thresholds`, `Finding`, `CheckSkipped`.
- Produces: `check(conn, thresholds) -> list[Finding]`

- [ ] **Step 1: Write the failing tests**

```python
def test_reports_slow_query(admin, monitor_dsn):
    # 3 calls of: select pg_sleep(0.06); thresholds query_warning_ms=50, query_min_calls=3
    assert found.severity == WARNING and "pg_sleep" in found.message
    assert found.values["calls"] == 3 and found.values["mean_ms"] > 50

def test_ignores_few_calls(...):       # same query, query_min_calls=10 -> not reported
def test_query_text_is_cut(...):       # 500-character query -> len(values["query"]) == 200
def test_skipped_without_extension(...):  # a database where it was not created
    assert exc.value.reason == "pg_stat_statements not installed"
```

- [ ] **Step 2:** Run `pytest tests/postgres/test_queries.py`. Expected: import error.
- [ ] **Step 3:** Implement. Limit to the current database, order by `total_exec_time` descending, take `query_limit` rows over the warning threshold. Error `ObjectNotInPrerequisiteState` means not preloaded: raise `CheckSkipped("pg_stat_statements not preloaded", ...)`. Next steps cover `shared_preload_libraries`, the restart, and `CREATE EXTENSION`.
- [ ] **Step 4:** Run again. Expected: PASS.
- [ ] **Step 5:** Commit: `Add slow query check`

### Task 5: Unused indexes

**Files:** Create `engines/postgres/indexes.py`; test `tests/postgres/test_indexes.py`

**Interfaces — Produces:** `check(conn, thresholds)`; `severity_for(stats_days: float | None, min_days: int) -> Severity`

- [ ] **Step 1: Write the failing tests**

```python
@pytest.mark.parametrize("days,expected", [(41, WARNING), (30, WARNING), (29, INFO), (None, INFO)])
def test_severity(days, expected):
    assert severity_for(days, 30) == expected

def test_only_plain_unused_index_is_reported(admin, monitor_dsn):
    # one table with a primary key, a unique index, an exclusion constraint,
    # and plain index "orders_old_idx"; index_min_mb=0; none scanned
    assert [x.object for x in found] == [f"{schema}.orders_old_idx"]
    assert "replica" in found[0].next_step

def test_used_or_small_index_is_not_reported(...):
```

- [ ] **Step 2:** Run `pytest tests/postgres/test_indexes.py`. Expected: import error.
- [ ] **Step 3:** Implement. Exclude `indisprimary`, `indisunique`, `indisexclusion` and `not indisvalid`. Age comes from `pg_stat_database.stats_reset`, which is NULL on a server never reset: the message then says "collection start unknown".
- [ ] **Step 4:** Run again. Expected: PASS.
- [ ] **Step 5:** Commit: `Add unused index check`

### Task 6: Table bloat

**Files:** Create `engines/postgres/bloat.py`; test `tests/postgres/test_bloat.py`

**Interfaces — Produces:** `check(conn, thresholds)`; `check_exact(conn, thresholds, table: str) -> list[Finding]`; `severity_for(pct: float, size_bytes: int, thresholds) -> Severity | None`

- [ ] **Step 1: Write the failing tests**

```python
@pytest.mark.parametrize("pct,mb,expected", [
    (31, 101, WARNING), (31, 99, None), (30, 500, None), (61, 1025, CRITICAL), (61, 500, WARNING)])
def test_severity(pct, mb, expected): ...

def test_estimate_finds_bloat(admin, primary_dsn):
    # 200,000 rows with repeat('x',200), autovacuum off, delete every second row,
    # vacuum analyze; a second table left clean; size thresholds 1 MB
    assert [x.object for x in found] == [f"{schema}.orders"]
    assert 45 <= found[0].values["bloat_pct"] <= 55
    assert "estimated" in found[0].message

def test_skipped_without_read_access(monitor_dsn):
    assert "pg_read_all_data" in exc.value.next_step

def test_never_analyzed_tables_are_one_info(...):
def test_exact_with_monitor_role_and_quoted_name(monitor_dsn):
    # table "Order Items", bloated the same way
    # check_exact(conn, t, f'{schema}."Order Items"') -> bloat_pct between 45 and 55
def test_exact_unknown_table_is_skipped(...):
```

- [ ] **Step 2:** Run `pytest tests/postgres/test_bloat.py`. Expected: import error.
- [ ] **Step 3:** Implement. Ordinary tables only (`relkind = 'r'`), no system schemas. This estimate gave 50.7% against 49.7% measured on PostgreSQL 16:

```sql
with widths as (
  select schemaname, tablename, sum((1 - null_frac) * avg_width) as data_width,
         bool_or(null_frac > 0) as has_nulls, count(*) as cols
  from pg_stats group by 1, 2)
-- row_bytes  = 4 + ceil((23 + (has_nulls ? ceil(cols / 8.0) : 0)) / 8.0) * 8
--                + ceil(data_width / 8.0) * 8
-- need_pages = ceil(reltuples * row_bytes / ((block_size - 24) * fillfactor / 100.0))
-- bloat_pct  = greatest(0, 100 * (1 - need_pages / relpages))
```

`fillfactor` comes from `reloptions`, default 100. If user tables exist but none have visible statistics, and at least one has `reltuples >= 0`, raise `CheckSkipped`. Exact: resolve the name with `to_regclass`, then `dead_tuple_percent + free_percent` from `pgstattuple`.
- [ ] **Step 4:** Run again. Expected: PASS.
- [ ] **Step 5:** Commit: `Add table bloat check`

### Task 7: Replication lag

**Files:** Create `engines/postgres/replication.py`; test `tests/postgres/test_replication.py`

**Interfaces — Produces:** `check(conn, thresholds)`; `severity_for(seconds: float | None, lag_bytes: int | None, thresholds) -> Severity | None`

- [ ] **Step 1: Write the failing tests**

```python
@pytest.mark.parametrize("seconds,mb,expected", [
    (31, 0, WARNING), (0.2, 101, WARNING), (301, 0, CRITICAL), (0.2, 1025, CRITICAL),
    (30, 100, None), (None, 0, None)])
def test_severity(seconds, mb, expected): ...

def test_paused_replica_seen_from_primary(...):
    # pg_wal_replay_pause() on the standby, write over 5 MB, lag_warning_mb=1
    assert found.severity == WARNING and found.values["lag_bytes"] > 1024 * 1024

def test_paused_replica_seen_from_standby(...):   # lag_warning_seconds=1, wait 2 s -> WARNING
def test_idle_standby_is_caught_up(...):          # replay resumed, wait 2 s -> no WARNING
def test_no_replicas_is_info(...):                # evaluate with no rows
```

- [ ] **Step 2:** Run `pytest tests/postgres/test_replication.py`. Expected: import error.
- [ ] **Step 3:** Implement. On a primary use `replay_lag` and `pg_wal_lsn_diff(pg_current_wal_lsn(), replay_lsn)`, one finding per replica; either limit is enough. On a standby, equal receive and replay positions mean no lag; otherwise use `now() - pg_last_xact_replay_timestamp()`. The no-replica INFO says that disconnected replicas are not visible. Always resume replay in the test's cleanup.
- [ ] **Step 4:** Run again. Expected: PASS.
- [ ] **Step 5:** Commit: `Add replication lag check`

### Task 8: Command line and README

**Files:** Create `src/dbhealth/cli.py`; modify `README.md`; test `tests/postgres/test_cli.py`

**Interfaces**
- Consumes: everything above.
- Produces: `dbhealth check postgres [--dsn TEXT] [--config FILE] [--exact SCHEMA.TABLE] [--timeout SECONDS] [--json]`

- [ ] **Step 1: Write the failing tests** (click's `CliRunner`)

```python
def test_bad_login_hides_password():
    # --dsn "host=/nonexistent user=x password=s3cret"
    assert r.exit_code == 3 and "s3cret" not in r.output
def test_malformed_dsn_hides_password():   # --dsn "password=s3cret nonsense"; same assertions
def test_healthy_database(...):
    assert r.exit_code == 0 and "No problems found" in r.output
def test_json_and_warning_exit_code(...):  # one bloated table, lowered size limits
    assert r.exit_code == 1 and json.loads(r.stdout)["findings"]
def test_bad_config_exits_3(...):
```

- [ ] **Step 2:** Run `pytest tests/postgres/test_cli.py`. Expected: import error.
- [ ] **Step 3:** Implement. Without `--dsn`, the usual `PG*` variables apply. `--exact` replaces the bloat estimate; other checks still run. Errors go to stderr. For a malformed DSN print a fixed message, not psycopg's text, which can quote the input.
- [ ] **Step 4:** Write the README in English: what it does, sample output, install, creating the login (`pg_monitor`, optional `pg_read_all_data` and what it exposes), thresholds, exit codes, running the tests, and "Planned: Oracle, MySQL, SQL Server". Recommend a service file or `PGPASSFILE` over a password in `--dsn`.
- [ ] **Step 5:** Run `pytest`. Expected: all PASS.
- [ ] **Step 6:** Commit: `Add command line and README`
