from __future__ import annotations

import pytest

from schoolsync.domain.models import ColumnSpec
from schoolsync.domain.versioning import apply_column_overrides, classify_change, compute_schema_hash


def _col(
    source_name: str,
    meaning: str,
    col_type: str = "text",
    can_be_empty: bool = False,
    part_of_id: bool = False,
    confidence: float | None = 0.9,
) -> ColumnSpec:
    return ColumnSpec(
        source_name=source_name,
        meaning=meaning,
        type=col_type,
        can_be_empty=can_be_empty,
        part_of_id=part_of_id,
        confidence=confidence,
    )


def test_schema_hash_ignores_confidence_and_column_order():
    v1 = [_col("A", "student_id", part_of_id=True, confidence=0.95), _col("B", "marks", "integer", confidence=0.8)]
    v2 = [_col("B", "marks", "integer", confidence=0.99), _col("A", "student_id", part_of_id=True, confidence=0.5)]
    assert compute_schema_hash(v1) == compute_schema_hash(v2)
    assert classify_change(v1, v2) == (None, False)


def test_first_version():
    v1 = [_col("A", "student_id", part_of_id=True)]
    assert classify_change(None, v1) == ("first_version", False)


def test_column_added_optional_auto_approves_but_new_id_needs_review():
    v1 = [_col("A", "student_id", part_of_id=True)]
    v2_ok = v1 + [_col("House", "house", can_be_empty=True)]
    assert classify_change(v1, v2_ok) == ("column_added", False)

    v2_id = v1 + [_col("Sec", "section", part_of_id=True)]
    assert classify_change(v1, v2_id) == ("column_added", True)


def test_column_removed_required_needs_review_optional_does_not():
    v1 = [
        _col("ID", "student_id", part_of_id=True),
        _col("DOB", "date_of_birth", can_be_empty=False),
        _col("Remarks", "remarks", can_be_empty=True),
    ]
    # Removing optional Remarks -> safe
    assert classify_change(v1, [v1[0], v1[1]]) == ("column_removed", False)
    # Removing required DOB -> needs review
    assert classify_change(v1, [v1[0], v1[2]]) == ("column_removed", True)


def test_column_renamed_preserves_id_and_required():
    v1 = [_col("Roll_No", "student_id", part_of_id=True, can_be_empty=False)]
    v2 = [_col("Student_Code", "student_id", part_of_id=True, can_be_empty=False)]
    assert classify_change(v1, v2) == ("column_renamed", False)


def test_type_widened_integer_to_decimal():
    v1 = [_col("ID", "student_id", part_of_id=True), _col("Marks", "marks", "integer", can_be_empty=True)]
    v2 = [_col("ID", "student_id", part_of_id=True), _col("Marks", "marks", "decimal", can_be_empty=True)]
    assert classify_change(v1, v2) == ("type_widened", False)

    # Narrowing decimal -> integer is 'other' and needs review
    assert classify_change(v2, v1) == ("other", True)


def test_apply_column_overrides():
    base = [
        _col("Roll_No", "student_id", "integer", part_of_id=True),
        _col("Marks", "marks", "integer", can_be_empty=True),
    ]
    merged = apply_column_overrides(
        base,
        [
            {"source_name": "Roll_No", "type": "text"},
            {"source_name": "Marks", "empty_values": ["AB"]},
        ],
    )
    assert merged[0].type == "text"
    assert merged[1].empty_values == ("AB",)

    with pytest.raises(ValueError):
        apply_column_overrides(base, [{"source_name": "Ghost", "type": "text"}])
