"""Labeled pair datasets for duplicate-decision evaluation.

Pairs are the frozen comparison unit for CL-13: every baseline sees the same
left/right texts and timestamps, and callers keep candidate retrieval recall
separate from adjudication quality. Text stays local; reports carry only
aggregate metrics.

The JSON format is intentionally small and strict. It never requires real chat
data, and synthetic fixtures belong in the repository while authorized local
holdouts stay outside Git.
"""
from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from enum import Enum
from pathlib import Path
from typing import Any

_MAX_PAIRS = 100_000
_MAX_TEXT_CHARS = 100_000
_MAX_PATH_BYTES = 32 * 1024 * 1024


class EvaluationDatasetError(ValueError):
    """Raised when a labeled pair dataset is malformed or leaks a split."""


class PairLabel(str, Enum):
    """Gold relation labels; only ``duplicate`` is a positive merge target."""

    duplicate = "duplicate"
    same_event_update = "same_event_update"
    contradiction = "contradiction"
    same_meme_template = "same_meme_template"
    unrelated = "unrelated"
    uncertain = "uncertain"


class EvaluationSplit(str, Enum):
    calibration = "calibration"
    holdout = "holdout"


@dataclass(frozen=True)
class LabeledPair:
    """One frozen left/right comparison with local-only text."""

    pair_id: str
    left_evidence_id: str
    right_evidence_id: str
    left_text: str
    right_text: str
    left_sent_at: datetime
    right_sent_at: datetime
    label: PairLabel
    split: EvaluationSplit
    group_id: str
    retrieved_rank: int | None = None

    def __post_init__(self) -> None:
        for name in ("pair_id", "left_evidence_id", "right_evidence_id", "group_id"):
            value = getattr(self, name)
            if not isinstance(value, str) or not value.strip():
                raise EvaluationDatasetError(f"{name} must be a non-empty string")
        if self.left_evidence_id == self.right_evidence_id:
            raise EvaluationDatasetError("pair endpoints must reference distinct messages")
        for name in ("left_text", "right_text"):
            value = getattr(self, name)
            if not isinstance(value, str) or not value.strip():
                raise EvaluationDatasetError(f"{name} must be a non-empty string")
            if len(value) > _MAX_TEXT_CHARS:
                raise EvaluationDatasetError(f"{name} exceeds {_MAX_TEXT_CHARS} characters")
        for name in ("left_sent_at", "right_sent_at"):
            value = getattr(self, name)
            if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
                raise EvaluationDatasetError(f"{name} must be timezone-aware")
        if not isinstance(self.label, PairLabel):
            raise EvaluationDatasetError("label must be a PairLabel")
        if not isinstance(self.split, EvaluationSplit):
            raise EvaluationDatasetError("split must be an EvaluationSplit")
        if self.retrieved_rank is not None and (
            isinstance(self.retrieved_rank, bool)
            or not isinstance(self.retrieved_rank, int)
            or self.retrieved_rank < 1
        ):
            raise EvaluationDatasetError("retrieved_rank must be a positive integer or None")

    def ordered_texts(self) -> tuple[str, str]:
        """Return ``(older, newer)`` text, breaking equal timestamps by ID."""
        if (self.left_sent_at, self.left_evidence_id) <= (
            self.right_sent_at,
            self.right_evidence_id,
        ):
            return self.left_text, self.right_text
        return self.right_text, self.left_text

    def candidate_row(self) -> dict[str, Any]:
        """Minimal retrieval candidate without local text."""
        if self.retrieved_rank is None:
            raise EvaluationDatasetError("pair has no retrieved_rank")
        return {
            "left_evidence_id": self.left_evidence_id,
            "right_evidence_id": self.right_evidence_id,
            "rank": self.retrieved_rank,
        }


@dataclass(frozen=True)
class EvaluationDataset:
    """A validated set of labeled pairs split by event/template group."""

    name: str
    version: str
    pairs: tuple[LabeledPair, ...]
    description: str = ""

    def __post_init__(self) -> None:
        object.__setattr__(self, "pairs", tuple(self.pairs))
        if not isinstance(self.name, str) or not self.name.strip():
            raise EvaluationDatasetError("name must be a non-empty string")
        if not isinstance(self.version, str) or not self.version.strip():
            raise EvaluationDatasetError("version must be a non-empty string")
        if not isinstance(self.description, str):
            raise EvaluationDatasetError("description must be a string")
        if not 1 <= len(self.pairs) <= _MAX_PAIRS:
            raise EvaluationDatasetError(f"pairs must contain between 1 and {_MAX_PAIRS} entries")
        pair_ids: set[str] = set()
        evidence_pairs: set[tuple[str, str]] = set()
        group_splits: dict[str, EvaluationSplit] = {}
        for pair in self.pairs:
            if not isinstance(pair, LabeledPair):
                raise EvaluationDatasetError("pairs must contain LabeledPair values")
            if pair.pair_id in pair_ids:
                raise EvaluationDatasetError(f"duplicate pair_id: {pair.pair_id}")
            pair_ids.add(pair.pair_id)
            evidence_key = (
                (pair.left_evidence_id, pair.right_evidence_id)
                if pair.left_evidence_id < pair.right_evidence_id
                else (pair.right_evidence_id, pair.left_evidence_id)
            )
            if evidence_key in evidence_pairs:
                raise EvaluationDatasetError(
                    "the same evidence pair appears more than once"
                )
            evidence_pairs.add(evidence_key)
            previous = group_splits.get(pair.group_id)
            if previous is not None and previous is not pair.split:
                raise EvaluationDatasetError(
                    f"group {pair.group_id!r} leaks across calibration and holdout"
                )
            group_splits[pair.group_id] = pair.split

    def pairs_for_split(self, split: EvaluationSplit) -> tuple[LabeledPair, ...]:
        if not isinstance(split, EvaluationSplit):
            raise EvaluationDatasetError("split must be an EvaluationSplit")
        return tuple(pair for pair in self.pairs if pair.split is split)

    def duplicate_pairs(self, split: EvaluationSplit) -> list[tuple[str, str]]:
        return [
            (pair.left_evidence_id, pair.right_evidence_id)
            for pair in self.pairs_for_split(split)
            if pair.label is PairLabel.duplicate
        ]

    def candidates(self, split: EvaluationSplit) -> list[dict[str, Any]]:
        return [
            pair.candidate_row()
            for pair in self.pairs_for_split(split)
            if pair.retrieved_rank is not None
        ]

    def message_count(self, split: EvaluationSplit) -> int:
        ids: set[str] = set()
        for pair in self.pairs_for_split(split):
            ids.add(pair.left_evidence_id)
            ids.add(pair.right_evidence_id)
        return len(ids)

    def to_metadata(self) -> dict[str, Any]:
        """Aggregate, text-free metadata safe for reports."""
        splits: dict[str, Any] = {}
        for split in EvaluationSplit:
            selected = self.pairs_for_split(split)
            if not selected:
                continue
            splits[split.value] = {
                "pairs": len(selected),
                "messages": self.message_count(split),
                "duplicates": len(self.duplicate_pairs(split)),
            }
        return {
            "name": self.name,
            "version": self.version,
            "pairs": len(self.pairs),
            "splits": splits,
        }


_DATASET_KEYS = frozenset({"name", "version", "description", "pairs"})
_PAIR_KEYS = frozenset({
    "pair_id",
    "left_evidence_id",
    "right_evidence_id",
    "left_text",
    "right_text",
    "left_sent_at",
    "right_sent_at",
    "label",
    "split",
    "group_id",
    "retrieved_rank",
})
_REQUIRED_PAIR_KEYS = _PAIR_KEYS - {"retrieved_rank"}


def _require_mapping(name: str, value: Any) -> Mapping[str, Any]:
    if not isinstance(value, Mapping):
        raise EvaluationDatasetError(f"{name} must be a mapping")
    return value


def _require_string(name: str, value: Any) -> str:
    if not isinstance(value, str) or not value.strip():
        raise EvaluationDatasetError(f"{name} must be a non-empty string")
    return value


def _parse_time(name: str, value: Any) -> datetime:
    if isinstance(value, datetime):
        parsed = value
    elif isinstance(value, str) and value.strip():
        try:
            parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
        except ValueError as error:
            raise EvaluationDatasetError(f"{name} is not an ISO-8601 timestamp") from error
    else:
        raise EvaluationDatasetError(f"{name} must be an ISO-8601 timestamp")
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise EvaluationDatasetError(f"{name} must be timezone-aware")
    return parsed


def _parse_enum(name: str, value: Any, enum_type: type[Enum]) -> Enum:
    if isinstance(value, enum_type):
        return value
    if not isinstance(value, str):
        raise EvaluationDatasetError(f"{name} must be a string")
    try:
        return enum_type(value)
    except ValueError as error:
        allowed = ", ".join(member.value for member in enum_type)
        raise EvaluationDatasetError(f"{name} must be one of: {allowed}") from error


def load_evaluation_dataset(raw: Mapping[str, Any]) -> EvaluationDataset:
    """Validate and load an in-memory dataset mapping."""
    data = _require_mapping("dataset", raw)
    unknown = set(data) - _DATASET_KEYS
    if unknown:
        raise EvaluationDatasetError(f"unknown dataset keys: {sorted(unknown)}")
    raw_pairs = data.get("pairs")
    if isinstance(raw_pairs, (str, bytes)) or not isinstance(raw_pairs, (list, tuple)):
        raise EvaluationDatasetError("pairs must be a list")
    if not 1 <= len(raw_pairs) <= _MAX_PAIRS:
        raise EvaluationDatasetError(f"pairs must contain between 1 and {_MAX_PAIRS} entries")
    pairs: list[LabeledPair] = []
    for index, item in enumerate(raw_pairs):
        pair_data = _require_mapping(f"pairs[{index}]", item)
        missing = _REQUIRED_PAIR_KEYS - set(pair_data)
        unknown_pair = set(pair_data) - _PAIR_KEYS
        if missing:
            raise EvaluationDatasetError(f"pairs[{index}] is missing keys: {sorted(missing)}")
        if unknown_pair:
            raise EvaluationDatasetError(f"pairs[{index}] has unknown keys: {sorted(unknown_pair)}")
        rank = pair_data.get("retrieved_rank")
        if rank is not None and (
            isinstance(rank, bool) or not isinstance(rank, int) or rank < 1
        ):
            raise EvaluationDatasetError(f"pairs[{index}].retrieved_rank must be positive or null")
        pairs.append(LabeledPair(
            pair_id=_require_string(f"pairs[{index}].pair_id", pair_data["pair_id"]),
            left_evidence_id=_require_string(
                f"pairs[{index}].left_evidence_id",
                pair_data["left_evidence_id"],
            ),
            right_evidence_id=_require_string(
                f"pairs[{index}].right_evidence_id",
                pair_data["right_evidence_id"],
            ),
            left_text=_require_string(f"pairs[{index}].left_text", pair_data["left_text"]),
            right_text=_require_string(f"pairs[{index}].right_text", pair_data["right_text"]),
            left_sent_at=_parse_time(f"pairs[{index}].left_sent_at", pair_data["left_sent_at"]),
            right_sent_at=_parse_time(f"pairs[{index}].right_sent_at", pair_data["right_sent_at"]),
            label=_parse_enum(f"pairs[{index}].label", pair_data["label"], PairLabel),
            split=_parse_enum(f"pairs[{index}].split", pair_data["split"], EvaluationSplit),
            group_id=_require_string(f"pairs[{index}].group_id", pair_data["group_id"]),
            retrieved_rank=rank,
        ))
    description = data.get("description", "")
    if not isinstance(description, str):
        raise EvaluationDatasetError("description must be a string")
    return EvaluationDataset(
        name=_require_string("name", data.get("name")),
        version=_require_string("version", data.get("version")),
        pairs=tuple(pairs),
        description=description,
    )


def load_evaluation_dataset_file(path: str | Path) -> EvaluationDataset:
    """Load a UTF-8 JSON dataset with a bounded on-disk size."""
    target = Path(path)
    try:
        size = target.stat().st_size
    except OSError as error:
        raise EvaluationDatasetError("dataset file is not readable") from error
    if size > _MAX_PATH_BYTES:
        raise EvaluationDatasetError("dataset file exceeds the size limit")
    try:
        raw = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as error:
        raise EvaluationDatasetError("dataset file is not valid UTF-8 JSON") from error
    return load_evaluation_dataset(raw)
