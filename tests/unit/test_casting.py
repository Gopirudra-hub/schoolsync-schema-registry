from __future__ import annotations

import datetime
from decimal import Decimal

import pytest

from schoolsync.domain.casting import (
    cast_value,
    extract_trimmed,
    has_leading_zero,
    is_date_ambiguous,
    normalize_empty_values,
)


class TestExtractTrimmed:
    def test_missing_none_whitespace_and_empty_values(self):
        empties = normalize_empty_values(["AB", " N/A "])
        assert extract_trimmed({}, "Marks", empties) == (True, None, None)
        assert extract_trimmed({"Marks": None}, "Marks", empties) == (True, None, None)
        assert extract_trimmed({"Marks": "   "}, "Marks", empties) == (True, None, "   ")
        assert extract_trimmed({"Marks": " AB "}, "Marks", empties) == (True, None, " AB ")
        assert extract_trimmed({"Marks": "N/A"}, "Marks", empties) == (True, None, "N/A")
        assert extract_trimmed({"Marks": " 78 "}, "Marks", empties) == (False, "78", " 78 ")


class TestCastValue:
    @pytest.mark.parametrize(
        "raw,expected",
        [("0", 0), ("-12", -12), ("+42", 42), ("0078", 78)],
    )
    def test_integer_valid(self, raw, expected):
        assert cast_value(raw, "integer") == (True, expected)

    @pytest.mark.parametrize("raw", ["12.5", "1,000", "AB", "1e5", "999999999999999999999"])
    def test_integer_invalid(self, raw):
        assert cast_value(raw, "integer") == (False, None)

    @pytest.mark.parametrize(
        "raw,expected",
        [("78.5", Decimal("78.5")), (".5", Decimal("0.5")), ("100", Decimal("100")), ("-0.25", Decimal("-0.25"))],
    )
    def test_decimal_valid(self, raw, expected):
        assert cast_value(raw, "decimal") == (True, expected)

    @pytest.mark.parametrize("raw", ["1,234.5", "12.", "AB", ".", "1e3"])
    def test_decimal_invalid(self, raw):
        assert cast_value(raw, "decimal") == (False, None)

    @pytest.mark.parametrize("raw", ["y", "Y", "yes", "YES", "true", "T", "1"])
    def test_boolean_true(self, raw):
        assert cast_value(raw, "boolean") == (True, True)

    @pytest.mark.parametrize("raw", ["n", "N", "no", "NO", "false", "F", "0"])
    def test_boolean_false(self, raw):
        assert cast_value(raw, "boolean") == (True, False)

    @pytest.mark.parametrize("raw", ["P", "A", "2", "maybe"])
    def test_boolean_invalid(self, raw):
        assert cast_value(raw, "boolean") == (False, None)

    @pytest.mark.parametrize(
        "raw,fmt,expected",
        [
            ("15/06/2026", "DD/MM/YYYY", datetime.date(2026, 6, 15)),
            ("06/15/2026", "MM/DD/YYYY", datetime.date(2026, 6, 15)),
            ("15-06-2026", "DD-MM-YYYY", datetime.date(2026, 6, 15)),
            ("06-15-2026", "MM-DD-YYYY", datetime.date(2026, 6, 15)),
            ("2026-06-15", "YYYY-MM-DD", datetime.date(2026, 6, 15)),
            ("05-Jul-2026", "DD-Mon-YYYY", datetime.date(2026, 7, 5)),
            ("29/02/2024", "DD/MM/YYYY", datetime.date(2024, 2, 29)),
        ],
    )
    def test_date_valid(self, raw, fmt, expected):
        assert cast_value(raw, "date", fmt) == (True, expected)

    @pytest.mark.parametrize(
        "raw,fmt",
        [
            ("31/02/2026", "DD/MM/YYYY"),  # fake calendar date must fail
            ("29/02/2026", "DD/MM/YYYY"),  # non-leap year
            ("15-06-2026", "DD/MM/YYYY"),  # wrong separator
            ("5/6/2026", "DD/MM/YYYY"),    # missing leading zero
            ("2026/06/15", "YYYY-MM-DD"),
            ("05-Xyz-2026", "DD-Mon-YYYY"),
            ("15/06/2026", None),
        ],
    )
    def test_date_invalid(self, raw, fmt):
        assert cast_value(raw, "date", fmt) == (False, None)


class TestLeadingZerosAndAmbiguousDates:
    @pytest.mark.parametrize("raw", ["000123", "07.5", "-07", "+001", "00"])
    def test_leading_zeros_detected(self, raw):
        assert has_leading_zero(raw) is True

    @pytest.mark.parametrize("raw", ["0", "0.5", "-0.5", "+0.0", ".5", "100", "7"])
    def test_leading_zeros_not_false_positive(self, raw):
        assert has_leading_zero(raw) is False

    def test_date_ambiguous(self):
        assert is_date_ambiguous("06/07/2026", "DD/MM/YYYY") is True
        assert is_date_ambiguous("12-12-2026", "DD-MM-YYYY") is True
        assert is_date_ambiguous("15/06/2026", "DD/MM/YYYY") is False
        assert is_date_ambiguous("2026-06-07", "YYYY-MM-DD") is False
        assert is_date_ambiguous("05-Jul-2026", "DD-Mon-YYYY") is False
