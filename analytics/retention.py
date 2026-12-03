"""Explicit local run-retention settings and purge results."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any

MAX_AGE_DAYS = 3650
MAX_RUNS = 10_000


@dataclass(frozen=True)
class RetentionPolicy:
    """At least one bound is required; deletion applies only to terminal runs."""

    max_age_days: int | None = None
    max_runs: int | None = None

    def __post_init__(self) -> None:
        if self.max_age_days is None and self.max_runs is None:
            raise ValueError("retention policy requires max_age_days or max_runs")
        if self.max_age_days is not None and (
            isinstance(self.max_age_days, bool)
            or not isinstance(self.max_age_days, int)
            or not 1 <= self.max_age_days <= MAX_AGE_DAYS
        ):
            raise ValueError(f"max_age_days must be between 1 and {MAX_AGE_DAYS}")
        if self.max_runs is not None and (
            isinstance(self.max_runs, bool)
            or not isinstance(self.max_runs, int)
            or not 1 <= self.max_runs <= MAX_RUNS
        ):
            raise ValueError(f"max_runs must be between 1 and {MAX_RUNS}")

    def to_dict(self) -> dict[str, Any]:
        return {
            "max_age_days": self.max_age_days,
            "max_runs": self.max_runs,
        }


@dataclass(frozen=True)
class RetentionPurgeResult:
    deleted_run_ids: tuple[str, ...]
    kept: int
    skipped_active: int
    skipped_invalid: int
    failed: int

    @property
    def deleted(self) -> int:
        return len(self.deleted_run_ids)

    def to_dict(self) -> dict[str, Any]:
        return {
            "deleted": self.deleted,
            "deleted_run_ids": list(self.deleted_run_ids),
            "kept": self.kept,
            "skipped_active": self.skipped_active,
            "skipped_invalid": self.skipped_invalid,
            "failed": self.failed,
        }
