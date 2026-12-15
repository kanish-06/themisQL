"""Thorough tests for strict/lenient result-set comparison."""

import datetime as dt
from decimal import Decimal

import pytest
from themis_eval.comparator import (
    DEFAULT_NUMERIC_TOLERANCE,
    ComparisonResult,
    ResultSet,
    compare_results,
)


def rs(columns: list[str], rows: list[list[object]]) -> ResultSet:
    return ResultSet.from_rows(columns, rows)


def assert_both(gold: ResultSet, predicted: ResultSet, **kwargs: object) -> None:
    result = compare_results(gold, predicted, **kwargs)  # type: ignore[arg-type]
    assert result.strict_match is True
    assert result.lenient_match is True


def assert_neither(gold: ResultSet, predicted: ResultSet, **kwargs: object) -> None:
    result = compare_results(gold, predicted, **kwargs)  # type: ignore[arg-type]
    assert result.strict_match is False
    assert result.lenient_match is False


def test_reordered_columns_are_matched_by_value_signature() -> None:
    gold = rs(["customer_id", "total"], [[1, 100], [2, 250]])
    predicted = rs(["amount", "who"], [[100, 1], [250, 2]])

    result = compare_results(gold, predicted)

    assert result == ComparisonResult(
        strict_match=True,
        lenient_match=True,
        column_mapping=(1, 0),
    )


def test_reordered_rows_match_as_multiset() -> None:
    gold = rs(["id", "amount"], [[1, 10], [2, 20], [3, 30]])
    predicted = rs(["id", "amount"], [[3, 30], [1, 10], [2, 20]])

    result = compare_results(gold, predicted)

    assert result.strict_match is True
    assert result.lenient_match is True


def test_duplicate_rows_are_compared_as_multisets() -> None:
    gold = rs(["id"], [[1], [1], [2]])
    predicted = rs(["id"], [[2], [1], [1]])
    assert_both(gold, predicted)

    wrong_duplicate = rs(["id"], [[1], [2], [2]])
    assert_neither(gold, wrong_duplicate)


def test_order_sensitive_requires_exact_row_order_but_ignores_aliases() -> None:
    gold = rs(["rank", "name"], [[1, "a"], [2, "b"]])
    same_order = rs(["label", "position"], [["a", 1], ["b", 2]])
    swapped_rows = rs(["rank", "name"], [[2, "b"], [1, "a"]])

    assert_both(gold, same_order, order_sensitive=True)
    assert_neither(gold, swapped_rows, order_sensitive=True)
    assert_both(gold, swapped_rows, order_sensitive=False)


def test_nulls_match_only_nulls() -> None:
    gold = rs(["a", "b"], [[None, 1], [None, None]])
    same = rs(["x", "y"], [[None, 1], [None, None]])
    assert_both(gold, same)

    assert_neither(gold, rs(["a", "b"], [[0, 1], [None, None]]))
    assert_neither(gold, rs(["a", "b"], [["", 1], [None, None]]))
    assert_neither(gold, rs(["a", "b"], [["null", 1], [None, None]]))


def test_strings_strip_trailing_whitespace_only() -> None:
    gold = rs(["status"], [["C"], ["S"]])
    trailing = rs(["status"], [["C  \t"], ["S\n"]])
    leading = rs(["status"], [[" C"], ["S"]])

    assert_both(gold, trailing)
    assert_neither(gold, leading)


def test_extra_columns_fail_strict_but_pass_lenient() -> None:
    gold = rs(["id", "total"], [[1, 10], [2, 20]])
    predicted = rs(["id", "total", "extra"], [[1, 10, "note"], [2, 20, "note"]])

    result = compare_results(gold, predicted)

    assert result.strict_match is False
    assert result.lenient_match is True
    assert result.column_mapping == (0, 1)

    wrong_extra = rs(["id", "total", "extra"], [[1, 99, "note"], [2, 20, "note"]])
    assert_neither(gold, wrong_extra)


def test_lenient_allows_extra_column_with_duplicate_gold_signature() -> None:
    gold = rs(["a", "b"], [[1, 1], [1, 1]])
    predicted = rs(["x", "dup", "y"], [[1, 9, 1], [1, 8, 1]])

    result = compare_results(gold, predicted)

    assert result.strict_match is False
    assert result.lenient_match is True
    assert result.column_mapping == (0, 2)


def test_identical_values_repeated_across_several_columns() -> None:
    gold = rs(["a", "b", "c"], [[1, 1, 1], [1, 2, 1]])
    predicted = rs(["z", "y", "x"], [[1, 1, 1], [1, 2, 1]])
    assert_both(gold, predicted)

    # Every column has the same value signature {1, 1, 2}, but the row
    # multisets differ: gold has three rows with one 2 each, predicted has a
    # row of all 2s and two all-1 rows. No column permutation can align them.
    repeated_gold = rs(["a", "b", "c"], [[1, 1, 2], [1, 2, 1], [2, 1, 1]])
    repeated_predicted = rs(["x", "y", "z"], [[2, 2, 2], [1, 1, 1], [1, 1, 1]])
    assert_neither(repeated_gold, repeated_predicted)


def test_duplicate_column_signatures_require_joint_row_mapping() -> None:
    gold = rs(["a", "b"], [[1, 2], [2, 1]])
    predicted_bad = rs(["x", "y"], [[1, 1], [2, 2]])
    predicted_good = rs(["x", "y"], [[2, 1], [1, 2]])

    assert_neither(gold, predicted_bad)
    assert_both(gold, predicted_good)


def test_single_row_scalar_results_match_by_value_only() -> None:
    gold = rs(["count"], [[45964]])
    predicted = rs(["COUNT(*) AS total"], [[45964]])

    result = compare_results(gold, predicted)

    assert result.strict_match is True
    assert result.lenient_match is True


def test_both_empty_results_match_with_column_count_rules() -> None:
    gold = rs(["a", "b"], [])
    same = rs(["x", "y"], [])
    extra = rs(["x", "y", "z"], [])

    assert_both(gold, same)
    assert_both(gold, same, order_sensitive=True)

    result = compare_results(gold, extra)
    assert result.strict_match is False
    assert result.lenient_match is True

    assert_neither(gold, rs(["x"], []))


def test_one_empty_result_never_matches() -> None:
    gold = rs(["a"], [[1]])
    empty = rs(["a"], [])

    assert_neither(gold, empty)
    assert_neither(empty, gold)


def test_differing_row_counts_never_match() -> None:
    gold = rs(["a"], [[1], [1]])
    fewer = rs(["a"], [[1]])
    more = rs(["a"], [[1], [1], [1]])

    assert_neither(gold, fewer)
    assert_neither(gold, more)


def test_booleans_never_match_numbers() -> None:
    true_vs_one = compare_results(rs(["flag"], [[True]]), rs(["flag"], [[1]]))
    false_vs_zero = compare_results(rs(["flag"], [[False]]), rs(["flag"], [[0]]))
    bool_vs_decimal = compare_results(rs(["flag"], [[True]]), rs(["flag"], [[Decimal("1")]]))

    assert true_vs_one == ComparisonResult(strict_match=False, lenient_match=False)
    assert false_vs_zero == ComparisonResult(strict_match=False, lenient_match=False)
    assert bool_vs_decimal == ComparisonResult(strict_match=False, lenient_match=False)
    assert_both(rs(["flag"], [[True]]), rs(["flag"], [[True]]))


def test_decimal_int_float_equivalence() -> None:
    ints = rs(["n"], [[10]])
    decimals = rs(["n"], [[Decimal("10.0")]])
    floats = rs(["n"], [[10.0]])
    assert_both(ints, decimals)
    assert_both(ints, floats)
    assert_both(decimals, floats)

    fractional_decimal = rs(["n"], [[Decimal("12.5")]])
    fractional_float = rs(["n"], [[12.5]])
    assert_both(fractional_decimal, fractional_float)


def test_integers_compare_exactly_even_with_large_tolerance() -> None:
    gold = rs(["cents"], [[100]])
    predicted = rs(["cents"], [[101]])

    assert_neither(gold, predicted, numeric_tolerance=10.0)

    # A non-integral decimal written by SQL as Decimal is also not integer-like.
    assert_both(
        rs(["n"], [[100]]),
        rs(["n"], [[Decimal("100.00")]]),
        numeric_tolerance=0.0,
    )


def test_tolerance_boundaries_use_relative_difference_inclusively() -> None:
    # scale is max(1.5, 1.5000015) = 1.5000015; diff = 1.5e-6.
    gold = rs(["ratio"], [[Decimal("1.5")]])
    inside = rs(["ratio"], [[Decimal("1.5000015")]])
    on_boundary_float = rs(["ratio"], [[1.5000015]])
    outside = rs(["ratio"], [[Decimal("1.500002")]])

    assert DEFAULT_NUMERIC_TOLERANCE == 1e-6
    assert_both(gold, inside)
    assert_both(gold, on_boundary_float)
    assert_neither(gold, outside)


def test_case_level_numeric_tolerance_overrides_default() -> None:
    gold = rs(["ratio"], [[Decimal("1.5")]])
    predicted = rs(["ratio"], [[Decimal("1.5005")]])

    assert_neither(gold, predicted)
    assert_both(gold, predicted, numeric_tolerance=1e-3)

    close_gold = rs(["ratio"], [[Decimal("1.05")]])
    close_predicted = rs(["ratio"], [[Decimal("1.0500005")]])
    assert_both(close_gold, close_predicted)
    assert_neither(close_gold, close_predicted, numeric_tolerance=1e-9)


def test_case_level_numeric_tolerance_can_be_zero() -> None:
    gold = rs(["ratio"], [[Decimal("1.5")]])
    same = rs(["ratio"], [[Decimal("1.50")]])
    different = rs(["ratio"], [[Decimal("1.5000000001")]])

    assert_both(gold, same, numeric_tolerance=0.0)
    assert_neither(gold, different, numeric_tolerance=0.0)


def test_date_naive_timestamp_and_aware_timestamp_are_distinct_kinds() -> None:
    plain_date = rs(["d"], [[dt.date(2024, 1, 1)]])
    naive_timestamp = rs(["d"], [[dt.datetime(2024, 1, 1, 0, 0)]])
    aware_timestamp = rs(["d"], [[dt.datetime(2024, 1, 1, 0, 0, tzinfo=dt.UTC)]])

    assert_both(plain_date, rs(["x"], [[dt.date(2024, 1, 1)]]))
    assert_both(naive_timestamp, rs(["x"], [[dt.datetime(2024, 1, 1, 0, 0)]]))

    assert_neither(plain_date, naive_timestamp)
    assert_neither(plain_date, aware_timestamp)
    assert_neither(naive_timestamp, aware_timestamp)
    assert_neither(naive_timestamp, rs(["x"], [["2024-01-01"]]))


def test_aware_timestamps_compare_as_utc_instants() -> None:
    utc = dt.UTC
    eastern = dt.timezone(dt.timedelta(hours=-5))
    gold = rs(["ts"], [[dt.datetime(2024, 1, 1, 0, 0, tzinfo=utc)]])
    same_instant = rs(["ts"], [[dt.datetime(2023, 12, 31, 19, 0, tzinfo=eastern)]])
    other_instant = rs(["ts"], [[dt.datetime(2024, 1, 1, 1, 0, tzinfo=utc)]])

    assert_both(gold, same_instant)
    assert_neither(gold, other_instant)


def test_conflicting_types_never_match() -> None:
    assert_neither(rs(["v"], [[1]]), rs(["v"], [["1"]]))
    assert_neither(rs(["v"], [[1.0]]), rs(["v"], [["1.0"]]))
    assert_neither(rs(["v"], [[b"a"]]), rs(["v"], [["a"]]))


def test_invalid_numeric_tolerance_is_rejected() -> None:
    gold = rs(["n"], [[1]])
    with pytest.raises(ValueError, match="numeric_tolerance"):
        compare_results(gold, gold, numeric_tolerance=-1.0)
    with pytest.raises(ValueError, match="numeric_tolerance"):
        compare_results(gold, gold, numeric_tolerance=float("nan"))


def test_result_set_rejects_jagged_rows() -> None:
    with pytest.raises(ValueError, match="columns"):
        ResultSet.from_rows(["a", "b"], [[1]])
