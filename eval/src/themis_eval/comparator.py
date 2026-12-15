"""Execution result-set comparator for the evaluation harness.

Comparison semantics
--------------------
* Columns are matched by value signature, never by alias or position. Strict
  mode requires the predicted result to have exactly the gold column count;
  lenient mode allows extra predicted columns. Gold columns map injectively to
  predicted columns, including when several columns share the same signature.
* Rows are compared as a multiset unless ``order_sensitive`` is true, in which
  case row order must match after column alignment. Row counts must always match.
* NULL matches only NULL.
* Booleans match only booleans with the same value; ``True``/``False`` never
  compare equal to ``1``/``0``.
* ``int``, ``float`` and ``Decimal`` are normalized through ``Decimal`` (floats
  via their shortest decimal representation). Python ``int`` operands and
  integral ``Decimal`` values compare exactly. Other non-integer numeric values
  compare with a relative tolerance:
  ``abs(a - b) <= tolerance * max(abs(a), abs(b))``. The default relative
  tolerance is ``1e-6``; ``numeric_tolerance`` overrides it per comparison.
  Both-zero values are equal; NaN matches only NaN; infinities must match sign
  and magnitude exactly.
* Strings have trailing whitespace stripped before comparison; leading
  whitespace is significant.
* Dates, naive timestamps and timezone-aware timestamps are distinct kinds and
  never match across kinds. Aware timestamps are compared as UTC instants;
  naive timestamps and dates compare by value.
* Other values require the same runtime type and equality.
"""

from __future__ import annotations

import datetime as dt
import math
from collections import Counter
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

DEFAULT_NUMERIC_TOLERANCE = 1e-6


@dataclass(frozen=True)
class ResultSet:
    """Materialized query result: column names plus row tuples."""

    columns: tuple[str, ...]
    rows: tuple[tuple[Any, ...], ...]

    @classmethod
    def from_rows(
        cls,
        columns: Sequence[str],
        rows: Iterable[Sequence[Any]],
    ) -> ResultSet:
        column_tuple = tuple(columns)
        row_tuples = tuple(tuple(row) for row in rows)
        for row in row_tuples:
            if len(row) != len(column_tuple):
                raise ValueError(
                    f"row has {len(row)} values but result has {len(column_tuple)} columns"
                )
        return cls(columns=column_tuple, rows=row_tuples)


@dataclass(frozen=True)
class ComparisonResult:
    """Strict and lenient verdicts for one gold/predicted pair."""

    strict_match: bool
    lenient_match: bool
    column_mapping: tuple[int, ...] | None = None


def compare_results(
    gold: ResultSet,
    predicted: ResultSet,
    *,
    order_sensitive: bool = False,
    numeric_tolerance: float | None = None,
) -> ComparisonResult:
    """Compare predicted rows against gold rows under strict and lenient modes.

    Returns ``strict_match`` (exact column count) and ``lenient_match``
    (predicted may contain extra columns). A strict match implies a lenient
    match. ``column_mapping`` maps each gold column index to its matched
    predicted column index when lenient matching succeeds.
    """

    _validate_shape(gold)
    _validate_shape(predicted)
    tolerance = _resolve_tolerance(numeric_tolerance)

    if len(gold.rows) != len(predicted.rows):
        return ComparisonResult(strict_match=False, lenient_match=False)

    gold_count = len(gold.columns)
    predicted_count = len(predicted.columns)
    if gold_count > predicted_count:
        return ComparisonResult(strict_match=False, lenient_match=False)

    candidates: list[list[int]] = []
    for gold_index in range(gold_count):
        gold_column = [row[gold_index] for row in gold.rows]
        matching_predicted: list[int] = []
        for predicted_index in range(predicted_count):
            predicted_column = [row[predicted_index] for row in predicted.rows]
            if _columns_match(
                gold_column,
                predicted_column,
                order_sensitive=order_sensitive,
                tolerance=tolerance,
            ):
                matching_predicted.append(predicted_index)
        if not matching_predicted:
            return ComparisonResult(strict_match=False, lenient_match=False)
        candidates.append(matching_predicted)

    # Search column assignments, preferring the most constrained gold columns.
    # A complete assignment is verified against the whole rows so duplicate
    # column signatures cannot hide an incoherent row mapping.
    search_order = sorted(range(gold_count), key=lambda index: (len(candidates[index]), index))
    mapping = [-1] * gold_count
    used_predicted = [False] * predicted_count

    def search(depth: int) -> bool:
        if depth == len(search_order):
            mapped_rows = tuple(
                tuple(row[mapping[gold_index]] for gold_index in range(gold_count))
                for row in predicted.rows
            )
            return _rows_match(
                gold.rows,
                mapped_rows,
                order_sensitive=order_sensitive,
                tolerance=tolerance,
            )

        gold_index = search_order[depth]
        for predicted_index in candidates[gold_index]:
            if used_predicted[predicted_index]:
                continue
            used_predicted[predicted_index] = True
            mapping[gold_index] = predicted_index
            if search(depth + 1):
                return True
            used_predicted[predicted_index] = False
            mapping[gold_index] = -1
        return False

    if not search(0):
        return ComparisonResult(strict_match=False, lenient_match=False)

    strict = gold_count == predicted_count
    return ComparisonResult(
        strict_match=strict,
        lenient_match=True,
        column_mapping=tuple(mapping),
    )


def _validate_shape(result_set: ResultSet) -> None:
    width = len(result_set.columns)
    for row in result_set.rows:
        if len(row) != width:
            raise ValueError(f"row has {len(row)} values but result has {width} columns")


def _resolve_tolerance(numeric_tolerance: float | None) -> float:
    if numeric_tolerance is None:
        return DEFAULT_NUMERIC_TOLERANCE
    if not math.isfinite(numeric_tolerance) or numeric_tolerance < 0:
        raise ValueError("numeric_tolerance must be a finite non-negative number")
    return numeric_tolerance


def _columns_match(
    left: Sequence[Any],
    right: Sequence[Any],
    *,
    order_sensitive: bool,
    tolerance: float,
) -> bool:
    if len(left) != len(right):
        return False
    if not left:
        return True
    if order_sensitive:
        return all(_values_match(a, b, tolerance) for a, b in zip(left, right, strict=True))
    return _multiset_match(left, right, tolerance)


def _rows_match(
    left: Sequence[Sequence[Any]],
    right: Sequence[Sequence[Any]],
    *,
    order_sensitive: bool,
    tolerance: float,
) -> bool:
    if len(left) != len(right):
        return False
    if not left:
        return True
    if order_sensitive:
        return all(_row_values_match(a, b, tolerance) for a, b in zip(left, right, strict=True))

    left_keys = Counter(tuple(_canonical_key(cell) for cell in row) for row in left)
    right_keys = Counter(tuple(_canonical_key(cell) for cell in row) for row in right)
    if left_keys == right_keys:
        return True
    return _perfect_matching(
        len(left),
        len(right),
        lambda i, j: _row_values_match(left[i], right[j], tolerance),
    )


def _row_values_match(left: Sequence[Any], right: Sequence[Any], tolerance: float) -> bool:
    return len(left) == len(right) and all(
        _values_match(a, b, tolerance) for a, b in zip(left, right, strict=True)
    )


def _multiset_match(
    left: Sequence[Any],
    right: Sequence[Any],
    tolerance: float,
) -> bool:
    if len(left) != len(right):
        return False
    if not left:
        return True
    left_keys = Counter(_canonical_key(value) for value in left)
    right_keys = Counter(_canonical_key(value) for value in right)
    if left_keys == right_keys:
        return True
    return _perfect_matching(
        len(left),
        len(right),
        lambda i, j: _values_match(left[i], right[j], tolerance),
    )


def _perfect_matching(
    left_count: int,
    right_count: int,
    edge: Callable[[int, int], bool],
) -> bool:
    if left_count != right_count:
        return False
    if left_count == 0:
        return True

    adjacency = [
        [right_index for right_index in range(right_count) if edge(left_index, right_index)]
        for left_index in range(left_count)
    ]
    if any(not neighbors for neighbors in adjacency):
        return False

    match_right = [-1] * right_count

    def augment(left_index: int, seen: list[bool]) -> bool:
        for right_index in adjacency[left_index]:
            if seen[right_index]:
                continue
            seen[right_index] = True
            matched_left = match_right[right_index]
            if matched_left == -1 or augment(matched_left, seen):
                match_right[right_index] = left_index
                return True
        return False

    return all(augment(left_index, [False] * right_count) for left_index in range(left_count))


def _is_number(value: object) -> bool:
    return isinstance(value, (int, float, Decimal)) and not isinstance(value, bool)


def _to_decimal(value: int | float | Decimal) -> Decimal:
    if isinstance(value, Decimal):
        return value
    if isinstance(value, int):
        return Decimal(value)
    return Decimal(str(value))


def _is_integer_like(value: int | float | Decimal) -> bool:
    if isinstance(value, bool):
        return False
    if isinstance(value, int):
        return True
    if isinstance(value, Decimal):
        return not value.is_nan() and not value.is_infinite() and value == value.to_integral_value()
    return False


def _numbers_match(
    left: int | float | Decimal,
    right: int | float | Decimal,
    tolerance: float,
) -> bool:
    left_decimal = _to_decimal(left)
    right_decimal = _to_decimal(right)

    if left_decimal.is_nan() or right_decimal.is_nan():
        return left_decimal.is_nan() and right_decimal.is_nan()
    if left_decimal.is_infinite() or right_decimal.is_infinite():
        return left_decimal == right_decimal

    if _is_integer_like(left) or _is_integer_like(right):
        return left_decimal == right_decimal
    if left_decimal == right_decimal:
        return True

    scale = max(abs(left_decimal), abs(right_decimal))
    if scale == 0:
        return True
    return abs(left_decimal - right_decimal) <= Decimal(str(tolerance)) * scale


def _is_aware(value: dt.datetime) -> bool:
    return value.tzinfo is not None and value.utcoffset() is not None


def _datetimes_match(left: dt.datetime, right: dt.datetime) -> bool:
    left_aware = _is_aware(left)
    right_aware = _is_aware(right)
    if left_aware != right_aware:
        return False
    if left_aware:
        return left.astimezone(dt.UTC) == right.astimezone(dt.UTC)
    return left == right


def _values_match(left: Any, right: Any, tolerance: float) -> bool:
    if left is None or right is None:
        return left is None and right is None

    if isinstance(left, bool) or isinstance(right, bool):
        return isinstance(left, bool) and isinstance(right, bool) and left == right

    if _is_number(left) and _is_number(right):
        return _numbers_match(left, right, tolerance)

    if isinstance(left, str) and isinstance(right, str):
        return left.rstrip() == right.rstrip()

    if isinstance(left, dt.datetime) or isinstance(right, dt.datetime):
        return (
            isinstance(left, dt.datetime)
            and isinstance(right, dt.datetime)
            and _datetimes_match(left, right)
        )

    if isinstance(left, dt.date) or isinstance(right, dt.date):
        return (
            isinstance(left, dt.date)
            and isinstance(right, dt.date)
            and not isinstance(left, dt.datetime)
            and not isinstance(right, dt.datetime)
            and left == right
        )

    return type(left) is type(right) and bool(left == right)


def _canonical_key(value: Any) -> tuple[Any, ...]:
    if value is None:
        return ("null",)
    if isinstance(value, bool):
        return ("bool", value)
    if _is_number(value):
        number = _to_decimal(value)
        if number.is_nan():
            return ("num", "nan")
        if number.is_infinite():
            return ("num", "-inf" if number < 0 else "+inf")
        if number == 0:
            return ("num", "0")
        return ("num", str(number.normalize()))
    if isinstance(value, str):
        return ("str", value.rstrip())
    if isinstance(value, dt.datetime):
        if _is_aware(value):
            return ("ts_tz", value.astimezone(dt.UTC).isoformat())
        return ("ts_naive", value.isoformat())
    if isinstance(value, dt.date):
        return ("date", value.isoformat())
    return ("other", type(value).__module__, type(value).__qualname__, repr(value))
