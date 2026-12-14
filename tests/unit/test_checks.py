from __future__ import annotations

import pytest

from schoolsync.domain.checks import data_checks_passed, decide_suggestion, evaluate_suggestion
from schoolsync.domain.models import ColumnSpec


def _col(
    source_name: str,
    meaning: str = "other",
    col_type: str = "text",
    can_be_empty: bool = False,
    part_of_id: bool = False,
    fmt: str | None = None,
    empty_values: tuple[str, ...] = (),
) -> ColumnSpec:
    return ColumnSpec(
        source_name=source_name,
        meaning=meaning,
        type=col_type,
        format=fmt,
        can_be_empty=can_be_empty,
        part_of_id=part_of_id,
        empty_values=empty_values,
    )


def _find(checks, name, column=None):
    return next((c for c in checks if c.check == name and c.column == column), None)


def test_missing_column_rejects_suggestion():
    cols = [_col("NoSuchCol", "student_id", part_of_id=True)]
    rows = [("a.csv", 1, {"Roll_No": "1"})]
    checks = evaluate_suggestion(cols, rows)
    exists = _find(checks, "column_exists", "NoSuchCol")
    assert exists is not None and not exists.passed and exists.failed == 1
    assert decide_suggestion(checks, False) == "rejected"
    assert data_checks_passed(checks) is False


def test_type_cast_threshold_0_1_percent():
    cols = [
        _col("ID", "student_id", part_of_id=True),
        _col("Marks", "marks", "integer", can_be_empty=True),
    ]
    # 1 bad in 1,000 -> 0.001 -> passes
    rows_pass = [("f.csv", i, {"ID": str(i), "Marks": "x" if i == 5 else str(i)}) for i in range(1, 1001)]
    checks_pass = evaluate_suggestion(cols, rows_pass)
    cast_pass = _find(checks_pass, "type_cast", "Marks")
    assert cast_pass.passed is True
    assert cast_pass.failed == 1 and cast_pass.checked == 1000
    assert decide_suggestion(checks_pass, False) == "approved"

    # 2 bad in 1,000 -> 0.002 -> fails -> needs_review
    rows_fail = [("f.csv", i, {"ID": str(i), "Marks": "x" if i in (5, 6) else str(i)}) for i in range(1, 1001)]
    checks_fail = evaluate_suggestion(cols, rows_fail)
    cast_fail = _find(checks_fail, "type_cast", "Marks")
    assert cast_fail.passed is False
    assert cast_fail.failed == 2
    assert decide_suggestion(checks_fail, False) == "needs_review"


def test_empty_values_override_fixes_marks_cast():
    cols = [
        _col("ID", "student_id", part_of_id=True),
        _col("Marks", "marks", "integer", can_be_empty=True, empty_values=("AB",)),
    ]
    rows = [
        ("f.csv", 1, {"ID": "1", "Marks": "78"}),
        ("f.csv", 2, {"ID": "2", "Marks": "AB"}),
    ]
    checks = evaluate_suggestion(cols, rows)
    cast = _find(checks, "type_cast", "Marks")
    assert cast.passed is True and cast.checked == 1 and cast.failed == 0
    assert decide_suggestion(checks, False) == "approved"


def test_leading_zeros_is_judgement_check():
    cols = [_col("Roll_No", "student_id", "integer", part_of_id=True)]
    rows = [("f.csv", 1, {"Roll_No": "000123"}), ("f.csv", 2, {"Roll_No": "0"})]
    checks = evaluate_suggestion(cols, rows)
    lz = _find(checks, "leading_zeros", "Roll_No")
    assert lz.passed is False and lz.failed == 1 and lz.checked == 2
    assert decide_suggestion(checks, False) == "needs_review"
    # Data checks still pass, so human approval is allowed to override judgement check.
    assert data_checks_passed(checks) is True


def test_date_ambiguous_fails_only_when_all_valid_dates_ambiguous():
    cols = [
        _col("ID", "student_id", part_of_id=True),
        _col("Exam_Date", "exam_date", "date", fmt="DD/MM/YYYY"),
    ]
    # All dates on/before 12th -> fails
    ambig_rows = [
        ("f.csv", 1, {"ID": "1", "Exam_Date": "06/07/2026"}),
        ("f.csv", 2, {"ID": "2", "Exam_Date": "12/03/2026"}),
    ]
    c1 = evaluate_suggestion(cols, ambig_rows)
    d1 = _find(c1, "date_ambiguous", "Exam_Date")
    assert d1.passed is False and d1.checked == 2 and d1.failed == 2
    assert data_checks_passed(c1) is True  # judgement check

    # One unambiguous date -> passes
    clear_rows = ambig_rows + [("f.csv", 3, {"ID": "3", "Exam_Date": "15/06/2026"})]
    c2 = evaluate_suggestion(cols, clear_rows)
    d2 = _find(c2, "date_ambiguous", "Exam_Date")
    assert d2.passed is True and d2.checked == 3 and d2.failed == 2


def test_id_checks_empty_and_duplicates_and_sample_limit():
    cols = [
        _col("Roll_No", "student_id", part_of_id=True),
        _col("Section", "section", part_of_id=True),
    ]
    rows = [
        ("a.csv", 1, {"Roll_No": "001", "Section": "A"}),
        ("a.csv", 2, {"Roll_No": " 001 ", "Section": "A"}),  # duplicate after trim
        ("a.csv", 3, {"Roll_No": "", "Section": "A"}),       # empty ID -> counted by id_not_empty, skipped by id_unique
    ]
    checks = evaluate_suggestion(cols, rows)
    id_ne = _find(checks, "id_not_empty")
    id_uniq = _find(checks, "id_unique")
    assert id_ne.passed is False and id_ne.failed == 1 and id_ne.checked == 3
    assert id_uniq.passed is False and id_uniq.failed == 1 and id_uniq.checked == 2
    assert id_uniq.sample_rows[0].source_row == 2
    assert data_checks_passed(checks) is False


def test_id_present_false_omits_id_not_empty_and_id_unique():
    cols = [_col("Name", "student_name", part_of_id=False)]
    rows = [("a.csv", 1, {"Name": "Asha"})]
    checks = evaluate_suggestion(cols, rows)
    assert _find(checks, "id_present").passed is False
    assert _find(checks, "id_not_empty") is None
    assert _find(checks, "id_unique") is None
    assert data_checks_passed(checks) is False
