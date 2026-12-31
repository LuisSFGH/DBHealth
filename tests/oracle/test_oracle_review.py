"""Regression checks for Oracle ranking, scope, measurement and grant safety.

The SQL tests use SQLite for the relational rules only; the Oracle integration
suite separately validates the real views and dialect.
"""
import sqlite3
import unittest
from datetime import datetime

from dbhealth.core.findings import Severity, exit_code
from dbhealth.core.report import render_json
from dbhealth.core.thresholds import Thresholds
from dbhealth.engines.oracle import queries, recovery
from dbhealth.engines.oracle.checks import grants


class OracleReviewTests(unittest.TestCase):
    def setUp(self):
        self.conn = sqlite3.connect(":memory:")
        self.addCleanup(self.conn.close)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("attach database ':memory:' as sys")
        self.conn.executescript("""
            create table sys.v_$sqlstats(sql_id text, executions int,
                last_active_time text, elapsed_time real, px_servers_executions int);
            create table sys.v_$sql(sql_id text, parsing_schema_name text);
            create table sys.dba_users(username text, oracle_maintained text);
            insert into sys.dba_users values ('APP','N'), ('SYS','Y');
            insert into sys.v_$sqlstats values
                ('warning',1000,'now',1000000000,0),
                ('critical',10,'now',60000000,0);
            insert into sys.v_$sql values ('warning','APP'), ('critical','APP');
        """)

    def query(self, limit=10):
        # Only the row-limit syntax differs for this small SQL model.
        sql = queries.SLOW_QUERIES.replace("fetch first :max_rows rows only", "limit :max_rows")
        return [dict(row) for row in self.conn.execute(sql, {
            "min_calls": 10, "warning_ms": 500, "critical_ms": 5000, "max_rows": limit
        })]

    def test_critical_precedes_warning_before_limit(self):
        self.assertEqual([r["sql_id"] for r in self.query(1)], ["critical"])

    def test_mixed_cursor_is_not_excluded(self):
        self.conn.execute("insert into sys.v_$sql values ('critical', 'SYS')")
        self.assertEqual(self.query()[0]["cursor_scope"], "mixed")

    def test_system_only_is_excluded(self):
        self.conn.execute("update sys.v_$sql set parsing_schema_name = 'SYS' where sql_id = 'critical'")
        self.assertEqual([r["sql_id"] for r in self.query()], ["warning"])

    def test_missing_or_unknown_cursor_is_retained(self):
        self.conn.execute("delete from sys.v_$sql where sql_id = 'critical'")
        self.assertEqual(self.query()[0]["cursor_scope"], "unknown")
        self.conn.execute("insert into sys.v_$sql values ('critical', 'SYS'), ('critical', 'MISSING')")
        self.assertEqual(self.query()[0]["cursor_scope"], "unknown")

    def test_parallel_timing_is_not_labeled_wall_clock(self):
        self.conn.execute("update sys.v_$sqlstats set px_servers_executions = 40 where sql_id = 'critical'")
        row = self.query()[0] | {"last_active": datetime(2026, 12, 30)}
        [found] = queries.evaluate([row], Thresholds())
        self.assertEqual(found.severity, Severity.CRITICAL)
        self.assertEqual(found.values["px_servers_executions"], 40)
        self.assertTrue(found.values["includes_parallel_worker_time"])
        self.assertIn("not wall-clock latency", found.message)
        self.assertIn("database_elapsed_per_execution", render_json([found]))

    def test_unknown_recovery_coverage_is_not_healthy(self):
        rows = [{"location": None, "limit_bytes": 0, "used_bytes": 0,
                 "reclaimable_bytes": 0, "con_id": 3}]
        for data in ([], rows, [rows[0] | {"location": "/fra", "limit_bytes": 100,
                                         "used_bytes": None}]):
            with self.subTest(data=data):
                findings = recovery.evaluate(data, Thresholds())
                self.assertEqual(exit_code(findings), 4)

    def test_confirmed_unconfigured_recovery_area(self):
        row = {"location": None, "limit_bytes": 0, "used_bytes": 0,
               "reclaimable_bytes": 0, "con_id": 0}
        [found] = recovery.evaluate([row], Thresholds())
        self.assertEqual(found.severity, Severity.INFO)
        self.assertEqual(exit_code([found]), 0)

    def test_preserve_recovery_warning_and_incomplete_measurement(self):
        row = {"location": "/fra", "limit_bytes": 100, "used_bytes": 90,
               "reclaimable_bytes": 0, "con_id": 0}
        found = recovery.evaluate([row, row | {"used_bytes": None}], Thresholds())
        self.assertEqual([f.severity for f in found], [Severity.WARNING, Severity.SKIPPED])

    def test_quote_canonical_monitor_account(self):
        self.assertEqual(grants("recovery", "Case Sensitive"),
                         'GRANT SELECT ON sys.v_$recovery_file_dest TO "Case Sensitive";')
        self.assertEqual(grants("recovery", "name; --"),
                         'GRANT SELECT ON sys.v_$recovery_file_dest TO "name; --";')
