from __future__ import annotations

import datetime
import re
from decimal import Decimal, InvalidOperation
from typing import Any

from schoolsync.domain.models import AMBIGUOUS_DATE_FORMATS

_INT_RE = re.compile(r"^[+-]?\d+$")
_DEC_RE = re.compile(r"^[+-]?(?:\d+(?:\.\d+)?|\.\d+)$")
_LEADING_ZERO_RE = re.compile(r"^[+-]?0\d")

_DMY_SLASH_RE = re.compile(r"^(\d{2})/(\d{2})/(\d{4})$")
_DMY_DASH_RE = re.compile(r"^(\d{2})-(\d{2})-(\d{4})$")
_YMD_DASH_RE = re.compile(r"^(\d{4})-(\d{2})-(\d{2})$")
_DMONY_RE = re.compile(r"^(\d{2})-([A-Za-z]{3})-(\d{4})$")

_TRUE_VALUES = frozenset({"y", "yes", "true", "t", "1"})
_FALSE_VALUES = frozenset({"n", "no", "false", "f", "0"})

_MONTH_ABBR = {
    "jan": 1,
    "feb": 2,
    "mar": 3,
    "apr": 4,
    "may": 5,
    "jun": 6,
    "jul": 7,
    "aug": 8,
    "sep": 9,
    "oct": 10,
    "nov": 11,
    "dec": 12,
}

_INT64_MIN = -(2**63)
_INT64_MAX = 2**63 - 1


def normalize_empty_values(empty_values: tuple[str, ...] | list[str]) -> frozenset[str]:
    return frozenset(v.strip() for v in empty_values)


def extract_trimmed(
    row_data: dict[str, Any],
    source_name: str,
    empty_set: frozenset[str],
) -> tuple[bool, str | None, str | None]:
    """Inspect a raw JSON cell.

    Returns ``(is_empty, trimmed_value, raw_string_value)``:
    - ``is_empty`` is True when the key is missing, value is None, whitespace-only,
      or trimmed value matches ``empty_set``.
    - ``trimmed_value`` is the stripped string when non-empty, else None.
    - ``raw_string_value`` is the original string (or None if missing/None) for rejection logs.
    """
    if source_name not in row_data:
        return True, None, None
    raw = row_data[source_name]
    if raw is None:
        return True, None, None
    raw_str = raw if isinstance(raw, str) else str(raw)
    trimmed = raw_str.strip()
    if not trimmed or trimmed in empty_set:
        return True, None, raw_str
    return False, trimmed, raw_str


def has_leading_zero(trimmed: str) -> bool:
    """True for numeric strings with a leading zero followed by a digit (000123, 07.5; not 0 or 0.5)."""
    return _LEADING_ZERO_RE.match(trimmed) is not None


def _parse_date(trimmed: str, fmt: str) -> datetime.date | None:
    if fmt == "DD/MM/YYYY":
        m = _DMY_SLASH_RE.match(trimmed)
        if not m:
            return None
        day, month, year = int(m.group(1)), int(m.group(2)), int(m.group(3))
    elif fmt == "MM/DD/YYYY":
        m = _DMY_SLASH_RE.match(trimmed)
        if not m:
            return None
        month, day, year = int(m.group(1)), int(m.group(2)), int(m.group(3))
    elif fmt == "DD-MM-YYYY":
        m = _DMY_DASH_RE.match(trimmed)
        if not m:
            return None
        day, month, year = int(m.group(1)), int(m.group(2)), int(m.group(3))
    elif fmt == "MM-DD-YYYY":
        m = _DMY_DASH_RE.match(trimmed)
        if not m:
            return None
        month, day, year = int(m.group(1)), int(m.group(2)), int(m.group(3))
    elif fmt == "YYYY-MM-DD":
        m = _YMD_DASH_RE.match(trimmed)
        if not m:
            return None
        year, month, day = int(m.group(1)), int(m.group(2)), int(m.group(3))
    elif fmt == "DD-Mon-YYYY":
        m = _DMONY_RE.match(trimmed)
        if not m:
            return None
        month = _MONTH_ABBR.get(m.group(2).lower())
        if month is None:
            return None
        day, year = int(m.group(1)), int(m.group(3))
    else:
        return None

    try:
        return datetime.date(year, month, day)
    except ValueError:
        return None


def is_date_ambiguous(trimmed: str, fmt: str) -> bool:
    """For an already-valid date in an ambiguous format, True if swapping day & month is also a real date."""
    if fmt not in AMBIGUOUS_DATE_FORMATS:
        return False
    m = _DMY_SLASH_RE.match(trimmed) if "/" in fmt else _DMY_DASH_RE.match(trimmed)
    if not m:
        return False
    p1, p2, year = int(m.group(1)), int(m.group(2)), int(m.group(3))
    try:
        # Both (month=p1, day=p2) and (month=p2, day=p1) must be valid calendar dates.
        datetime.date(year, p1, p2)
        datetime.date(year, p2, p1)
        return True
    except ValueError:
        return False


def cast_value(trimmed: str, col_type: str, fmt: str | None = None) -> tuple[bool, Any]:
    """Strictly cast a trimmed non-empty string into the target Python value.

    Returns ``(ok, typed_value)``.
    """
    if col_type == "text":
        return True, trimmed

    if col_type == "integer":
        if not _INT_RE.match(trimmed):
            return False, None
        val = int(trimmed)
        if val < _INT64_MIN or val > _INT64_MAX:
            return False, None
        return True, val

    if col_type == "decimal":
        if not _DEC_RE.match(trimmed):
            return False, None
        try:
            return True, Decimal(trimmed)
        except InvalidOperation:
            return False, None

    if col_type == "boolean":
        low = trimmed.lower()
        if low in _TRUE_VALUES:
            return True, True
        if low in _FALSE_VALUES:
            return True, False
        return False, None

    if col_type == "date":
        if not fmt:
            return False, None
        parsed = _parse_date(trimmed, fmt)
        if parsed is None:
            return False, None
        return True, parsed

    return False, None
