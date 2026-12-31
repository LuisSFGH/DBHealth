# Oracle checks

`dbhealth check oracle` is tested on Oracle AI Database 26ai Free. Oracle 19c and 21c
are accepted but not tested; older versions are refused.

| Check | WARNING | CRITICAL |
|---|---|---|
| `queries`: slow SQL that is still in memory, from `V$SQLSTATS` | mean over 500 ms | mean over 5 s |
| `indexes`: unused index candidates, from `DBA_INDEX_USAGE` | never (INFO candidates only) | never |
| `tablespaces`: space used, against the largest size the tablespace may grow to | over 85% | over 97% |
| `recovery`: recovery area used by files that Oracle cannot delete yet | over 85% | over 97% |

```
$ dbhealth check oracle --dsn dbhost/FREEPDB1 --user dbhealth
CRITICAL  tablespaces  USERS: 98% of its 32.0 GB maximum used
          Add a data file or raise MAXSIZE, after checking that the disk has room. When it is full, statements that need more space fail.
SKIPPED   recovery     recovery area configuration or usage is unavailable
          Check recovery area configuration and visibility from the root container or database.
Assessment incomplete: one or more checks could not fully run.
Checks completed: 3/4.
```

## Licensing

DBHealth reads none of the views of the Diagnostics Pack or Tuning Pack, such as
the AWR history and active session history. A test in the project compares every view
it reads with a fixed list. This is not legal advice: check the
[licensing manual](https://docs.oracle.com/en/database/oracle/oracle-database/26/dblic/)
for your own edition.

## Install

```
.venv/bin/pip install ".[oracle]"
```

This adds Oracle's Python driver. An Oracle client is not needed.

## Create the login

Connect as SYS to the pluggable database that holds your data, not to the root
container. Use a login of its own:

```sql
CREATE USER dbhealth IDENTIFIED BY "choose-a-password";
GRANT CREATE SESSION TO dbhealth;

-- queries
GRANT SELECT ON sys.v_$sqlstats TO dbhealth;
GRANT SELECT ON sys.v_$sql TO dbhealth;
GRANT SELECT ON sys.dba_users TO dbhealth;

-- indexes (also needs dba_users)
GRANT SELECT ON sys.v_$index_usage_info TO dbhealth;
GRANT SELECT ON sys.dba_index_usage TO dbhealth;
GRANT SELECT ON sys.dba_indexes TO dbhealth;
GRANT SELECT ON sys.dba_segments TO dbhealth;
GRANT SELECT ON sys.dba_objects TO dbhealth;
GRANT SELECT ON sys.dba_constraints TO dbhealth;
GRANT SELECT ON sys.dba_cons_columns TO dbhealth;
GRANT SELECT ON sys.dba_ind_columns TO dbhealth;

-- tablespaces
GRANT SELECT ON sys.dba_tablespaces TO dbhealth;
GRANT SELECT ON sys.dba_tablespace_usage_metrics TO dbhealth;

-- recovery
GRANT SELECT ON sys.v_$recovery_file_dest TO dbhealth;
```

This gives no access to your tables. It does show the login SQL text, which can
contain values, although DBHealth never reads the text. A check without its grants is
listed as `SKIPPED`, with suggested privileges for the canonical session user.
Review the quoted account name and commands before executing them; DBHealth
never executes a GRANT.

## Connect

Put the password in `DBHEALTH_ORACLE_PASSWORD`, or leave it out to be asked for it.
A password in `--dsn` or `--user` is refused, because other users of the machine can
see command lines. For an encrypted connection, use a `tcps://` address.

| Option | Meaning |
|---|---|
| `--dsn TEXT` | Where to connect, for example `dbhost:1521/FREEPDB1` (required) |
| `--user NAME` | Login name (required) |
| `--config FILE` | TOML file with [thresholds](../README.md#thresholds) |
| `--timeout SECONDS` | Maximum time for one database round trip (default 10); not a whole-statement deadline |
| `--connect-timeout SECONDS` | TCP connection timeout per address (default 5, minimum 2) |
| `--skip CHECK` | Leave out `queries`, `indexes`, `tablespaces` or `recovery` on purpose; repeat for more |
| `--json` | Print the findings as JSON |

Exit codes and JSON reports work the same for every engine; see
[exit codes](../README.md#exit-codes) and [JSON reports](../README.md#json-reports).

## Good to know

- **One container at a time.** The checks see the container they connect to. Run them
  once for each pluggable database. SQL and index usage are instance-local
  observations on RAC: a load-balanced service does not assess the whole cluster.
  Connect to each instance explicitly if needed. JSON context includes
  `instance_name`, `instance_id` and `monitoring_scope: connected_instance`;
  shared storage metrics may repeat across instances.
- **`queries` sees only what is in memory.** Statements leave it when Oracle needs the
  room or restarts. SQL that contains values instead of bind variables counts as many
  different statements, each with few executions, and can be missed. Critical
  queries are prioritized before the result limit. SQL IDs with only currently
  visible Oracle-maintained cursors are excluded. Mixed application/system and
  unknown-ownership SQL IDs are retained and labeled; the aggregate measurements
  cannot be attributed exclusively to application users. The JSON `cursor_scope`
  is `mixed`, `application_observed` or `unknown`; even application-observed
  cursors do not establish historical ownership of every execution.
  `mean_ms` is database elapsed time per execution, not client wall-clock
  latency. Parallel execution can accumulate coordinator and worker time;
  the report includes `px_servers_executions`, `time_metric` and
  `includes_parallel_worker_time`. Severity uses the measured database time.
- **`indexes` is a starting point.** Oracle samples index use by default and writes it
  down every 15 minutes, so some use is missed. In a test on 26ai, 300 queries within
  a fraction of a second left no trace on 2 of 6 databases, while steady use was always
  recorded. An index for a short monthly job can therefore look unused. Unique indexes, and indexes that
  support a constraint or a foreign key, are never listed.
- **`tablespaces` does not see the disk.** A tablespace may be allowed to grow further
  than the disk has room for. Undo and temporary tablespaces are left out, because they
  reuse their space. So are those that are read-only or offline.
- **`recovery` covers only the recovery area.** A database-wide/root record with
  explicitly empty configuration is INFO; absent, ambiguous or incomplete
  measurements are SKIPPED. Run against a container with appropriate visibility.
  Quota usage may include files from previous recovery-area locations. If redo
  logs are archived elsewhere, monitor that storage separately.
- **Timeouts:** Oracle's driver limits individual database round trips and TCP
  connection attempts; a statement with several fetches or a multi-check run
  can take longer. Use an external job deadline if a whole-run bound is needed.
- **Not covered:** Data Guard, backups, blocking sessions and table bloat.

## Run the tests

They need a disposable database, because they create and drop users, tablespaces and
log files:

```
docker run -d -p 1521:1521 -e ORACLE_PASSWORD=only-for-this-test gvenzl/oracle-free:slim-faststart
.venv/bin/pip install -e ".[oracle,dev]"
DBHEALTH_TEST_ORACLE_HOST=localhost:1521 \
DBHEALTH_TEST_ORACLE_SYS_PASSWORD=only-for-this-test .venv/bin/pytest tests/oracle
```

One test waits for Oracle to write down index usage, which can take 15 minutes.
