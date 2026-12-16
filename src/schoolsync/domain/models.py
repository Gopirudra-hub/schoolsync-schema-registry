from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

MEANINGS: frozenset[str] = frozenset(
    {
        "student_id",
        "student_name",
        "class",
        "section",
        "date_of_birth",
        "admission_date",
        "house",
        "class_teacher",
        "room",
        "class_strength",
        "date",
        "attendance_status",
        "subject",
        "exam",
        "exam_date",
        "marks",
        "max_marks",
        "remarks",
        "other",
    }
)

COLUMN_TYPES: frozenset[str] = frozenset({"text", "integer", "decimal", "date", "boolean"})

DATE_FORMATS: frozenset[str] = frozenset(
    {
        "DD/MM/YYYY",
        "MM/DD/YYYY",
        "DD-MM-YYYY",
        "MM-DD-YYYY",
        "YYYY-MM-DD",
        "DD-Mon-YYYY",
    }
)

AMBIGUOUS_DATE_FORMATS: frozenset[str] = frozenset(
    {
        "DD/MM/YYYY",
        "MM/DD/YYYY",
        "DD-MM-YYYY",
        "MM-DD-YYYY",
    }
)

DATA_CHECK_NAMES: frozenset[str] = frozenset(
    {
        "column_exists",
        "type_cast",
        "not_empty",
        "id_present",
        "id_not_empty",
        "id_unique",
    }
)

JUDGEMENT_CHECK_NAMES: frozenset[str] = frozenset(
    {
        "leading_zeros",
        "date_ambiguous",
    }
)


@dataclass(frozen=True)
class ColumnSpec:
    source_name: str
    meaning: str
    type: str
    can_be_empty: bool
    part_of_id: bool
    format: str | None = None
    empty_values: tuple[str, ...] = ()
    confidence: float | None = None

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> ColumnSpec:
        empty_vals = data.get("empty_values") or []
        return cls(
            source_name=data["source_name"],
            meaning=data["meaning"],
            type=data["type"],
            format=data.get("format"),
            can_be_empty=bool(data["can_be_empty"]),
            part_of_id=bool(data["part_of_id"]),
            empty_values=tuple(str(v) for v in empty_vals),
            confidence=data.get("confidence"),
        )

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "source_name": self.source_name,
            "meaning": self.meaning,
            "type": self.type,
            "can_be_empty": self.can_be_empty,
            "part_of_id": self.part_of_id,
            "empty_values": list(self.empty_values),
        }
        if self.format is not None:
            out["format"] = self.format
        if self.confidence is not None:
            out["confidence"] = self.confidence
        return out

    def canonical_dict(self) -> dict[str, Any]:
        """Normalized representation used for equality/diffing (ignores AI confidence)."""
        return {
            "source_name": self.source_name,
            "meaning": self.meaning,
            "type": self.type,
            "format": self.format if self.type == "date" else None,
            "can_be_empty": self.can_be_empty,
            "part_of_id": self.part_of_id,
            "empty_values": sorted(set(v.strip() for v in self.empty_values)),
        }


@dataclass(frozen=True)
class SampleRow:
    source_file: str
    source_row: int

    def to_dict(self) -> dict[str, Any]:
        return {"source_file": self.source_file, "source_row": self.source_row}


@dataclass(frozen=True)
class CheckResult:
    check: str
    column: str | None
    passed: bool
    checked: int
    failed: int
    failure_rate: float
    sample_rows: list[SampleRow] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "check": self.check,
            "column": self.column,
            "passed": self.passed,
            "checked": self.checked,
            "failed": self.failed,
            "failure_rate": self.failure_rate,
            "sample_rows": [r.to_dict() for r in self.sample_rows],
        }
