"""Rules of the Oracle checks; these need neither a database nor the driver."""

import re
from datetime import datetime
from pathlib import Path

import pytest

from dbhealth.core.findings import Severity
from dbhealth.core.thresholds import Thresholds
from dbhealth.core.units import MB
from dbhealth.engines.oracle import indexes, queries, recovery, tablespaces
from dbhealth.engines.oracle.checks import CHECKS, VIEWS, grants

CRITICAL, WARNING, INFO, SKIPPED = (
    Severity.CRITICAL, Severity.WARNING, Severity.INFO, Severity.SKIPPED
)
GB = 1024 * MB

# None of these needs the Diagnostics or Tuning Pack. Check the licensing manual
# before adding one: https://docs.oracle.com/en/database/oracle/oracle-database/
ALLOWED = {
    "sys.dba_cons_columns", "sys.dba_constraints", "sys.dba_ind_columns",
    "sys.dba_index_usage", "sys.dba_indexes", "sys.dba_objects", "sys.dba_segments",
    "sys.dba_tablespace_usage_metrics", "sys.dba_tablespaces", "sys.dba_users",
    "sys.v_$index_usage_info", "sys.v_$recovery_file_dest", "sys.v_$sql", "sys.v_$sqlstats",
}


def test_only_views_that_need_no_licence_are_read():
    package = Path(queries.__file__).parent
    source = "\n".join(path.read_text() for path in package.glob("*.py")).lower()
    source = re.sub(r"#.*", "", source)
    named = set(re.findall(r"\b(?:sys\.)?(?:g?v_?\$|dba_|cdb_|all_|x\$)\w+", source))
    assert named == ALLOWED
    assert not re.search(r"\bdbms_(workload|sqltune|addm|advisor|perf)", source)


@pytest.mark.parametrize("name", CHECKS)
def test_every_view_of_a_check_is_in_its_grants(name):
    module = Path(queries.__file__).with_name(f"{name}.py").read_text().lower()
    used = set(re.findall(r"\bsys\.(?:v_\$|dba_)\w+", module))
    assert used == set(VIEWS[name])


def test_the_manual_lists_exactly_the_grants_that_are_needed():
    manual = Path(__file__).parents[2].joinpath("docs/oracle.md").read_text()
    documented = re.findall(r"GRANT SELECT ON (\S+) TO dbhealth;", manual)
    assert sorted(documented) == sorted({view for views in VIEWS.values() for view in views})


def test_grants_quote_and_name_the_login():
    assert grants("recovery", "DBHEALTH") == 'GRANT SELECT ON sys.v_$recovery_file_dest TO "DBHEALTH";'


@pytest.mark.parametrize("mean,severity", [(500, None), (501, WARNING), (5000, WARNING), (5001, CRITICAL)])
def test_slow_query_limits(mean, severity):
    row = {"sql_id": "7ws837zynp1zv", "calls": 20, "mean_ms": mean, "total_ms": mean * 20,
           "last_active": datetime(2026, 12, 30, 9, 15),
           "px_servers_executions": 0, "cursor_scope": "application_observed"}
    found = queries.evaluate([row], Thresholds())
    assert [x.severity for x in found] == ([severity] if severity else [])


def test_slow_query_says_when_it_last_ran():
    row = {"sql_id": "7ws837zynp1zv", "calls": 20, "mean_ms": 700, "total_ms": 14000,
           "last_active": datetime(2026, 12, 30, 9, 15),
           "px_servers_executions": 0, "cursor_scope": "application_observed"}
    [found] = queries.evaluate([row], Thresholds())
    assert found.engine == "oracle" and found.object == "7ws837zynp1zv"
    assert "20 executions" in found.message and "2026-12-30 09:15" in found.message
    assert found.values["last_active"] == "2026-12-30T09:15:00"


def index(**values):
    return {"name": "APP.I", "table_name": "APP.T", "size_bytes": 50 * MB, "days": 90.0} | values


def test_unused_index_is_info_and_names_the_doubt():
    [found] = indexes.evaluate([index()], sampled=True, thresholds=Thresholds())
    assert found.severity == INFO and found.object == "APP.I"
    assert "no recorded use" in found.message and "90 days" in found.message
    assert "sampled" in found.next_step and "too early" not in found.message


def test_young_index_is_too_early_to_judge():
    [found] = indexes.evaluate([index(days=3.2)], sampled=False, thresholds=Thresholds())
    assert "too early to judge" in found.message and "30 days" in found.next_step
    assert "sampled" not in found.next_step


@pytest.mark.parametrize("pct,severity", [(85, None), (85.1, WARNING), (97, WARNING), (97.1, CRITICAL)])
def test_tablespace_limits(pct, severity):
    row = {"name": "USERS", "used_bytes": pct * GB, "size_bytes": 100 * GB, "used_pct": pct}
    found = tablespaces.evaluate([row], Thresholds())
    assert [x.severity for x in found] == ([severity] if severity else [])


def test_tablespace_message():
    row = {"name": "USERS", "used_bytes": 30.72 * GB, "size_bytes": 32 * GB, "used_pct": 96.0}
    [found] = tablespaces.evaluate([row], Thresholds())
    assert found.message == "USERS: 96% of its 32.0 GB maximum used"


def test_tablespace_without_a_measurement_is_not_called_healthy():
    row = {"name": "NEW", "used_bytes": None, "size_bytes": None, "used_pct": None}
    [found] = tablespaces.evaluate([row], Thresholds())
    assert found.severity == SKIPPED and "NEW" in found.message


def area(used, reclaimable=0, limit=100 * GB):
    return {"location": "/fra", "limit_bytes": limit, "used_bytes": used * GB,
            "reclaimable_bytes": reclaimable * GB, "con_id": 0}


@pytest.mark.parametrize("used,reclaimable,severity", [
    (85, 0, None), (86, 0, WARNING), (98, 0, CRITICAL), (98, 50, None), (98, 10, WARNING),
])
def test_recovery_area_counts_only_space_oracle_cannot_reclaim(used, reclaimable, severity):
    found = recovery.evaluate([area(used, reclaimable)], Thresholds())
    assert [x.severity for x in found] == ([severity] if severity else [])


def test_confirmed_no_recovery_area_is_info():
    [found] = recovery.evaluate([area(0, limit=0) | {"location": None}], Thresholds())
    assert found.severity == INFO and "no recovery area" in found.message


@pytest.mark.parametrize("rows", [
    [], [area(0) | {"location": None}], [area(0, limit=0)],
    [area(0, limit=0) | {"location": None, "con_id": 3}],
    [area(0) | {"used_bytes": None}], [area(1, reclaimable=2)],
])
def test_unknown_recovery_area_is_incomplete(rows):
    [found] = recovery.evaluate(rows, Thresholds())
    assert found.severity == SKIPPED
