import pytest

from dbhealth.core.thresholds import load_thresholds


def test_defaults():
    t = load_thresholds(None)
    assert (t.query_warning_ms, t.query_critical_ms) == (500, 5000)
    assert (t.query_min_calls, t.query_limit) == (10, 10)
    assert (t.index_min_mb, t.index_min_stats_days) == (10, 30)
    assert (t.bloat_warning_pct, t.bloat_warning_mb) == (30, 100)
    assert (t.bloat_critical_pct, t.bloat_critical_mb) == (60, 1024)
    assert (t.lag_warning_seconds, t.lag_warning_mb) == (30, 100)
    assert (t.lag_critical_seconds, t.lag_critical_mb) == (300, 1024)
    assert (t.tablespace_warning_pct, t.tablespace_critical_pct) == (85, 97)
    assert (t.recovery_warning_pct, t.recovery_critical_pct) == (85, 97)


def test_toml_overrides_one_value(tmp_path):
    path = tmp_path / "dbhealth.toml"
    path.write_text("query_warning_ms = 50\n")
    t = load_thresholds(path)
    assert t.query_warning_ms == 50 and t.query_critical_ms == 5000


def test_unknown_key_is_named(tmp_path):
    path = tmp_path / "dbhealth.toml"
    path.write_text("query_warn = 50\n")
    with pytest.raises(ValueError, match="query_warn"):
        load_thresholds(path)


@pytest.mark.parametrize("name", ["tablespace", "recovery"])
def test_oracle_limits_must_be_in_order(tmp_path, name):
    path = tmp_path / "dbhealth.toml"
    path.write_text(f"{name}_warning_pct = 98\n")
    with pytest.raises(ValueError, match=f"{name}_warning_pct must not exceed"):
        load_thresholds(path)
