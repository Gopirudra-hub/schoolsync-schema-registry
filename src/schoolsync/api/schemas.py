from __future__ import annotations

import re
from typing import Literal

from pydantic import BaseModel, Field, field_validator, model_validator

from schoolsync.domain.models import COLUMN_TYPES, DATE_FORMATS, MEANINGS, ColumnSpec

DATASET_RE = re.compile(r"^[a-z][a-z0-9_]{0,62}$")

MeaningLiteral = Literal[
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
]

ColumnTypeLiteral = Literal["text", "integer", "decimal", "date", "boolean"]


class ColumnIn(BaseModel):
    source_name: str = Field(..., min_length=1, max_length=200)
    meaning: MeaningLiteral
    type: ColumnTypeLiteral
    format: str | None = None
    can_be_empty: bool
    part_of_id: bool
    empty_values: list[str] = Field(default_factory=list)
    confidence: float | None = Field(default=None, ge=0.0, le=1.0)

    @model_validator(mode="after")
    def _check_date_format(self) -> ColumnIn:
        if self.type == "date":
            if not self.format or self.format not in DATE_FORMATS:
                raise ValueError(
                    f"Date column '{self.source_name}' requires a valid format in {sorted(DATE_FORMATS)}."
                )
        return self

    def to_spec(self) -> ColumnSpec:
        return ColumnSpec(
            source_name=self.source_name,
            meaning=self.meaning,
            type=self.type,
            format=self.format if self.type == "date" else None,
            can_be_empty=self.can_be_empty,
            part_of_id=self.part_of_id,
            empty_values=tuple(self.empty_values),
            confidence=self.confidence,
        )


class SuggestionIn(BaseModel):
    tenant_id: str | None = None
    dataset: str
    columns: list[ColumnIn] = Field(..., min_length=1)

    @field_validator("dataset")
    @classmethod
    def _check_dataset(cls, v: str) -> str:
        if not DATASET_RE.match(v):
            raise ValueError("dataset must match ^[a-z][a-z0-9_]{0,62}$")
        return v

    @model_validator(mode="after")
    def _check_unique_columns(self) -> SuggestionIn:
        seen_src: set[str] = set()
        seen_meaning: set[str] = set()
        for col in self.columns:
            if col.source_name in seen_src:
                raise ValueError(f"Duplicate source_name '{col.source_name}' in suggestion.")
            seen_src.add(col.source_name)
            if col.meaning in seen_meaning:
                raise ValueError(f"Duplicate meaning '{col.meaning}' in suggestion.")
            seen_meaning.add(col.meaning)
        return self


class ColumnOverrideIn(BaseModel):
    source_name: str = Field(..., min_length=1, max_length=200)
    meaning: MeaningLiteral | None = None
    type: ColumnTypeLiteral | None = None
    format: str | None = None
    can_be_empty: bool | None = None
    part_of_id: bool | None = None
    empty_values: list[str] | None = None


class ApprovalIn(BaseModel):
    approved_by: str | None = None
    columns: list[ColumnOverrideIn] = Field(default_factory=list)


class BuildRequestIn(BaseModel):
    version: int = Field(..., ge=1)


class JoinSideIn(BaseModel):
    dataset: str = Field(..., min_length=1)
    column: MeaningLiteral
    version: int | None = Field(default=None, ge=1)


class JoinCheckIn(BaseModel):
    left: JoinSideIn
    right: JoinSideIn


def validate_merged_columns(columns: list[ColumnSpec]) -> None:
    """Validate merged ColumnSpec list after applying human approval overrides."""
    if not columns:
        raise ValueError("At least one column is required.")
    seen_src: set[str] = set()
    seen_meaning: set[str] = set()
    for col in columns:
        if col.meaning not in MEANINGS:
            raise ValueError(f"Invalid meaning '{col.meaning}'.")
        if col.type not in COLUMN_TYPES:
            raise ValueError(f"Invalid type '{col.type}'.")
        if col.type == "date" and (not col.format or col.format not in DATE_FORMATS):
            raise ValueError(
                f"Date column '{col.source_name}' requires a valid format in {sorted(DATE_FORMATS)}."
            )
        if col.source_name in seen_src:
            raise ValueError(f"Duplicate source_name '{col.source_name}'.")
        seen_src.add(col.source_name)
        if col.meaning in seen_meaning:
            raise ValueError(f"Duplicate meaning '{col.meaning}'.")
        seen_meaning.add(col.meaning)
