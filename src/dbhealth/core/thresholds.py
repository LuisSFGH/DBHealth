"""Limits that decide when a measurement becomes a finding."""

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


def load_thresholds(path: Path | None) -> Thresholds:
    """Return the defaults, overridden by the TOML file if one is given."""
    if path is None:
        return Thresholds()
    with open(path, "rb") as file:
        settings = tomllib.load(file)
    unknown = sorted(settings.keys() - {field.name for field in fields(Thresholds)})
    if unknown:
        raise ValueError(f"unknown setting in {path}: {', '.join(unknown)}")
    return Thresholds(**settings)
