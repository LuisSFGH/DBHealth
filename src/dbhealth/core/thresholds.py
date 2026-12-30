"""Limits that decide when a measurement becomes a finding."""

import math
import tomllib
from dataclasses import dataclass, fields
from pathlib import Path


@dataclass(frozen=True)
class Thresholds:
    query_warning_ms: float = 500
    query_critical_ms: float = 5000
    query_min_calls: int = 10
    query_limit: int = 10
    index_min_mb: float = 10
    index_min_stats_days: int = 30
    bloat_warning_pct: float = 30
    bloat_warning_mb: float = 100
    bloat_critical_pct: float = 60
    bloat_critical_mb: float = 1024
    lag_warning_seconds: float = 30
    lag_warning_mb: float = 100
    lag_critical_seconds: float = 300
    lag_critical_mb: float = 1024
    tablespace_warning_pct: float = 85
    tablespace_critical_pct: float = 97
    recovery_warning_pct: float = 85
    recovery_critical_pct: float = 97


def load_thresholds(path: Path | None) -> Thresholds:
    """Return the defaults, overridden by the TOML file if one is given."""
    if path is None:
        return Thresholds()
    with open(path, "rb") as file:
        try:
            settings = tomllib.load(file)
        except ValueError as error:  # also raised for text that is not UTF-8
            raise ValueError(f"{path} is not valid TOML: {error}") from None
    unknown = sorted(settings.keys() - {field.name for field in fields(Thresholds)})
    if unknown:
        raise ValueError(f"unknown setting in {path}: {', '.join(unknown)}")
    for name, value in settings.items():
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not value >= 0:
            raise ValueError(f"{name} in {path} must be a number, zero or more")
    integer_fields = {"query_min_calls", "query_limit", "index_min_stats_days"}
    for name, value in settings.items():
        if isinstance(value, float) and not math.isfinite(value):
            raise ValueError(f"{name} in {path} must be finite")
        if name in integer_fields and (not isinstance(value, int) or value > 2**63 - 1):
            raise ValueError(f"{name} in {path} must be an integer")
        if name.endswith("_pct") and value > 100:
            raise ValueError(f"{name} in {path} must be between 0 and 100")
    thresholds = Thresholds(**settings)
    if thresholds.query_limit < 1:
        raise ValueError("query_limit must be at least 1")
    for warning, critical in (
        ("query_warning_ms", "query_critical_ms"),
        ("bloat_warning_pct", "bloat_critical_pct"),
        ("bloat_warning_mb", "bloat_critical_mb"),
        ("lag_warning_seconds", "lag_critical_seconds"),
        ("lag_warning_mb", "lag_critical_mb"),
        ("tablespace_warning_pct", "tablespace_critical_pct"),
        ("recovery_warning_pct", "recovery_critical_pct"),
    ):
        if getattr(thresholds, warning) > getattr(thresholds, critical):
            raise ValueError(f"{warning} must not exceed {critical}")
    return thresholds
