from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Any

from schoolsync.domain.casting import (
    cast_value,
    extract_trimmed,
    has_leading_zero,
    is_date_ambiguous,
    normalize_empty_values,
)
from schoolsync.domain.models import (
    AMBIGUOUS_DATE_FORMATS,
    DATA_CHECK_NAMES,
    CheckResult,
    ColumnSpec,
    SampleRow,
)

MAX_SAMPLE_ROWS = 10
TYPE_CAST_MAX_FAILURE_RATE = 0.001


@dataclass
class _ColAccumulator:
    spec: ColumnSpec
    empty_set: frozenset[str]
    exists: bool = False
    non_empty: int = 0
    empty_count: int = 0
    empty_samples: list[SampleRow] = field(default_factory=list)
    cast_failed: int = 0
    cast_samples: list[SampleRow] = field(default_factory=list)
    lz_failed: int = 0
    lz_samples: list[SampleRow] = field(default_factory=list)
    date_valid: int = 0
    date_ambig: int = 0
    date_ambig_samples: list[SampleRow] = field(default_factory=list)


def _rate(failed: int, checked: int) -> float:
    return (failed / checked) if checked > 0 else 0.0


def evaluate_suggestion(
    columns: list[ColumnSpec],
    rows: Iterable[tuple[str, int, dict[str, Any]]],
) -> list[CheckResult]:
    """Run all 8 SchoolSync checks in a single streaming pass over ordered rows.

    ``rows`` must be yielded in ascending ``(source_file, source_row)`` order.
    Pure function: requires no database connection.
    """
    accs = [
        _ColAccumulator(spec=c, empty_set=normalize_empty_values(c.empty_values))
        for c in columns
    ]
    id_indices = [i for i, c in enumerate(columns) if c.part_of_id]
    has_id = bool(id_indices)

    total_rows = 0
    id_empty_failed = 0
    id_empty_samples: list[SampleRow] = []
    id_full_checked = 0
    id_dup_failed = 0
    id_dup_samples: list[SampleRow] = []
    seen_ids: set[tuple[str, ...]] = set()

    for source_file, source_row, row_data in rows:
        total_rows += 1
        id_parts: list[str] | None = [] if has_id else None
        id_missing = False

        for idx, acc in enumerate(accs):
            spec = acc.spec
            src = spec.source_name
            if not acc.exists and src in row_data:
                acc.exists = True

            is_empty, trimmed, _ = extract_trimmed(row_data, src, acc.empty_set)

            if is_empty:
                acc.empty_count += 1
                if not spec.can_be_empty and len(acc.empty_samples) < MAX_SAMPLE_ROWS:
                    acc.empty_samples.append(SampleRow(source_file, source_row))
                if spec.part_of_id:
                    id_missing = True
                continue

            assert trimmed is not None
            acc.non_empty += 1

            if spec.part_of_id and not id_missing and id_parts is not None:
                id_parts.append(trimmed)

            col_type = spec.type
            if col_type != "text":
                ok, _ = cast_value(trimmed, col_type, spec.format)
                if not ok:
                    acc.cast_failed += 1
                    if len(acc.cast_samples) < MAX_SAMPLE_ROWS:
                        acc.cast_samples.append(SampleRow(source_file, source_row))
                elif col_type == "date" and spec.format in AMBIGUOUS_DATE_FORMATS:
                    acc.date_valid += 1
                    if is_date_ambiguous(trimmed, spec.format):
                        acc.date_ambig += 1
                        if len(acc.date_ambig_samples) < MAX_SAMPLE_ROWS:
                            acc.date_ambig_samples.append(SampleRow(source_file, source_row))

                if col_type in ("integer", "decimal") and has_leading_zero(trimmed):
                    acc.lz_failed += 1
                    if len(acc.lz_samples) < MAX_SAMPLE_ROWS:
                        acc.lz_samples.append(SampleRow(source_file, source_row))

        if has_id:
            if id_missing:
                id_empty_failed += 1
                if len(id_empty_samples) < MAX_SAMPLE_ROWS:
                    id_empty_samples.append(SampleRow(source_file, source_row))
            else:
                id_full_checked += 1
                assert id_parts is not None
                key = tuple(id_parts)
                if key in seen_ids:
                    id_dup_failed += 1
                    if len(id_dup_samples) < MAX_SAMPLE_ROWS:
                        id_dup_samples.append(SampleRow(source_file, source_row))
                else:
                    seen_ids.add(key)

    results: list[CheckResult] = []

    # 1. Column checks in suggestion column order.
    for acc in accs:
        spec = acc.spec
        src = spec.source_name

        # column_exists
        results.append(
            CheckResult(
                check="column_exists",
                column=src,
                passed=acc.exists,
                checked=1,
                failed=0 if acc.exists else 1,
                failure_rate=0.0 if acc.exists else 1.0,
                sample_rows=[],
            )
        )

        # type_cast (for non-text columns)
        if spec.type != "text":
            rate = _rate(acc.cast_failed, acc.non_empty)
            results.append(
                CheckResult(
                    check="type_cast",
                    column=src,
                    passed=(acc.non_empty == 0) or (rate <= TYPE_CAST_MAX_FAILURE_RATE),
                    checked=acc.non_empty,
                    failed=acc.cast_failed,
                    failure_rate=rate,
                    sample_rows=acc.cast_samples,
                )
            )

        # leading_zeros (for integer / decimal columns)
        if spec.type in ("integer", "decimal"):
            results.append(
                CheckResult(
                    check="leading_zeros",
                    column=src,
                    passed=acc.lz_failed == 0,
                    checked=acc.non_empty,
                    failed=acc.lz_failed,
                    failure_rate=_rate(acc.lz_failed, acc.non_empty),
                    sample_rows=acc.lz_samples,
                )
            )

        # date_ambiguous (for day/month numeric date formats)
        if spec.type == "date" and spec.format in AMBIGUOUS_DATE_FORMATS:
            all_ambig = acc.date_valid > 0 and acc.date_ambig == acc.date_valid
            results.append(
                CheckResult(
                    check="date_ambiguous",
                    column=src,
                    passed=not all_ambig,
                    checked=acc.date_valid,
                    failed=acc.date_ambig,
                    failure_rate=_rate(acc.date_ambig, acc.date_valid),
                    sample_rows=acc.date_ambig_samples,
                )
            )

        # not_empty (for columns where can_be_empty is false)
        if not spec.can_be_empty:
            results.append(
                CheckResult(
                    check="not_empty",
                    column=src,
                    passed=acc.empty_count == 0,
                    checked=total_rows,
                    failed=acc.empty_count,
                    failure_rate=_rate(acc.empty_count, total_rows),
                    sample_rows=acc.empty_samples,
                )
            )

    # 2. Table-level checks.
    results.append(
        CheckResult(
            check="id_present",
            column=None,
            passed=has_id,
            checked=1,
            failed=0 if has_id else 1,
            failure_rate=0.0 if has_id else 1.0,
            sample_rows=[],
        )
    )

    if has_id:
        results.append(
            CheckResult(
                check="id_not_empty",
                column=None,
                passed=id_empty_failed == 0,
                checked=total_rows,
                failed=id_empty_failed,
                failure_rate=_rate(id_empty_failed, total_rows),
                sample_rows=id_empty_samples,
            )
        )
        results.append(
            CheckResult(
                check="id_unique",
                column=None,
                passed=id_dup_failed == 0,
                checked=id_full_checked,
                failed=id_dup_failed,
                failure_rate=_rate(id_dup_failed, id_full_checked),
                sample_rows=id_dup_samples,
            )
        )

    return results


def decide_suggestion(checks: list[CheckResult], change_needs_review: bool) -> str:
    """Return 'rejected', 'needs_review', or 'approved' for POST /suggestions."""
    if any(c.check == "column_exists" and not c.passed for c in checks):
        return "rejected"
    if any(not c.passed for c in checks) or change_needs_review:
        return "needs_review"
    return "approved"


def data_checks_passed(checks: list[CheckResult]) -> bool:
    """For POST /suggestions/{id}/approve: all hard data checks must pass."""
    return all(c.passed for c in checks if c.check in DATA_CHECK_NAMES)
