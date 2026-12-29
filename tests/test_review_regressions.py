"""Focused regression tests for the DBHealth correctness/security review."""
import json
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

from dbhealth.core.findings import Finding, Severity, exit_code
from dbhealth.core.report import render_json, render_text
from dbhealth.core.thresholds import Thresholds, load_thresholds
from dbhealth.engines.postgres import bloat, indexes, queries, replication

T = Thresholds()


class ReviewRegressions(unittest.TestCase):
    def test_sql_hidden_without_opt_in(self):
        row = {"queryid": "42", "query": "select 'synthetic-secret'", "mean_ms": 900,
               "total_ms": 9000, "calls": 10, "reset_command": None,
               "stats_reset": datetime(2026, 10, 1, tzinfo=timezone.utc)}
        finding = queries.evaluate(row, T)
        self.assertNotIn("query", finding.values)
        self.assertNotIn("synthetic-secret", render_json([finding]))
        self.assertIn("42", finding.message)

    def test_opt_in_scrubs_common_literals(self):
        for text in [
            "CREATE SUBSCRIPTION s CONNECTION 'postgresql://u:synthetic-secret@db/app' PUBLICATION p",
            "ALTER ROLE demo PASSWORD /* comment */ 'synthetic-secret'",
            "ALTER ROLE demo PASSWORD $tag$synthetic-secret$tag$",
            "select E'synthetic-secret' -- synthetic-secret",
        ]:
            with self.subTest(text=text):
                self.assertNotIn("synthetic-secret", queries.readable(text))

    def test_critical_order_before_display_limit(self):
        query = queries.SLOW_QUERIES.as_string()
        self.assertLess(query.index("order by (mean_exec_time > %(critical_ms)s) desc"),
                        query.index("total_exec_time desc"))
        self.assertLess(query.index("total_exec_time desc"), query.index("limit %(limit)s"))

    def test_incomplete_exit_code_and_text(self):
        skipped = Finding("postgres", "queries", Severity.SKIPPED, "", "unavailable", {}, "")
        self.assertEqual(exit_code([skipped]), 4)
        self.assertNotIn("No problems found", render_text([skipped]))
        self.assertIn("Assessment incomplete", render_text([skipped]))

    def test_incomplete_preserves_alert_severity(self):
        skipped = Finding("postgres", "bloat", Severity.SKIPPED, "", "unavailable", {}, "")
        warning = Finding("postgres", "queries", Severity.WARNING, "1", "slow", {}, "")
        critical = Finding("postgres", "replication", Severity.CRITICAL, "r", "behind", {}, "")
        self.assertEqual(exit_code([skipped, warning]), 1)
        self.assertEqual(exit_code([skipped, critical]), 2)
        report = json.loads(render_json([warning, skipped],
                           context={"database": "example"},
                           coverage={"queries": "completed", "bloat": "partial",
                                     "replication": "completed", "indexes": "completed"}))
        self.assertEqual(report["version"], 2)
        self.assertEqual(report["status"], "WARNING")
        self.assertFalse(report["assessment_complete"])
        self.assertEqual(report["summary"]["checks_completed"], 3)
        self.assertEqual(report["summary"]["checks_partial"], 1)
        self.assertEqual(report["context"]["database"], "example")

    def test_primary_zero_backlog_is_not_historical_lag(self):
        row = {"name": "r", "address": None, "state": "streaming",
               "lag_seconds": 400.0, "lag_bytes": 0}
        [finding] = replication.evaluate_primary([row], T)
        self.assertEqual(finding.severity, Severity.INFO)
        self.assertIsNone(finding.values["lag_seconds"])
        self.assertEqual(finding.values["recent_replay_seconds"], 400.0)

    def test_replica_unknown_position(self):
        row = {"name": "r", "address": None, "state": "startup",
               "lag_seconds": None, "lag_bytes": None}
        [finding] = replication.evaluate_primary([row], T)
        self.assertEqual(finding.severity, Severity.SKIPPED)
        self.assertIsNone(finding.values["lag_bytes"])

    def test_expected_replica_missing(self):
        [finding] = replication.evaluate_primary([], T, ("standby-a",))
        self.assertEqual(finding.severity, Severity.WARNING)
        self.assertEqual(finding.values["connection_state"], "missing")

    def test_disconnected_standby_is_incomplete(self):
        [finding] = replication.evaluate_standby(
            {"lag_seconds": 9000.0, "lag_bytes": 0, "receiving": False}, T)
        self.assertEqual(finding.severity, Severity.SKIPPED)
        self.assertIsNone(finding.values["lag_seconds"])

    def test_standby_replay_age_not_used_as_latency(self):
        [finding] = replication.evaluate_standby(
            {"lag_seconds": 9000.0, "lag_bytes": 100, "receiving": True}, T)
        self.assertEqual(finding.severity, Severity.INFO)
        self.assertIsNone(finding.values["lag_seconds"])
        self.assertEqual(finding.values["last_replay_age_seconds"], 9000.0)

    def test_invalid_configurations_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "bad.toml"
            for settings in ("query_limit=1.5", "query_limit=0", "lag_warning_seconds=inf",
                             "query_warning_ms=9000", "bloat_warning_pct=101",
                             "bloat_warning_mb=2048", "query_min_calls=2.0",
                             "lag_warning_seconds=nan", "index_min_mb=true"):
                with self.subTest(settings=settings):
                    path.write_text(settings)
                    with self.assertRaises(ValueError):
                        load_thresholds(path)

    def test_fillfactor_free_space(self):
        self.assertEqual(bloat.excess_free_pct(50, 50), 0)
        self.assertEqual(bloat.excess_free_pct(65, 50), 15)
        self.assertEqual(bloat.excess_free_pct(20, 100), 20)

    def test_index_age_is_not_index_history(self):
        finding = indexes.evaluate({"index": "s.i", "table": "s.t",
                                    "size_bytes": 20000000, "database_stats_days": 90}, T)
        self.assertEqual(finding.severity, Severity.INFO)
        self.assertIsNone(finding.values["index_observation_days"])
        self.assertEqual(finding.values["database_stats_days"], 90)


if __name__ == "__main__":
    unittest.main()
