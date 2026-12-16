"""Deterministic summary building and programmatic grounding checks.

The presenter never trusts free-form prose: it renders a short template directly
from the bounded result rows, then verifies every numeric and backticked entity
claim against the returned rows, columns and row count. Currency symbols,
thousands separators, percentages and standard one/two-decimal rounding are
normalized before comparison. Any ungrounded claim rejects the whole summary so
the caller can degrade safely to the table.
"""

from __future__ import annotations

import math
import re
from dataclasses import dataclass
from datetime import date, datetime, time
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from typing import Any

from themis_core.presenter.models import GroundingIssue, GroundingReport

SUMMARY_DIGIT_PLACEHOLDERS = 2
MAX_SUMMARY_VALUE_LENGTH = 80
MAX_SUMMARY_COLUMNS = 4

_NUMERIC_CLAIM_PATTERN = re.compile(
    r"(?<![\w.])"
    r"(?P<sign>-)?"
    r"(?P<currency>[$€£¥])?\s*"
    r"(?P<number>(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?)"
    r"(?P<percent>\s*%)?"
)
_BACKTICK_ENTITY_PATTERN = re.compile(r"`([^`\n]+)`")
_BACKTICK_SPAN_PATTERN = re.compile(r"`[^`\n]*`")


@dataclass(frozen=True, slots=True)
class _NumericClaim:
    raw: str
    value: Decimal
    decimals: int
    percent: bool


def build_summary(
    columns: tuple[str, ...],
    rows: tuple[tuple[Any, ...], ...],
    *,
    row_count: int | None = None,
    truncated: bool = False,
) -> str:
    """Build a concise summary strictly from the returned result shape."""

    resolved_row_count = len(rows) if row_count is None else row_count
    if not rows:
        return "The query returned no rows."

    if len(rows) == 1:
        row = rows[0]
        if not columns or not row:
            return "The query returned 1 row."
        if len(columns) == 1 and len(row) == 1:
            column = _summary_column(columns[0])
            return f"The query returned 1 row: `{column}` = {_summary_value(row[0])}."
        assignments = _format_row_assignments(columns, row)
        return f"The query returned 1 row: {assignments}."

    column_count = len(columns)
    lead = (
        f"The query returned {resolved_row_count} rows across {column_count} columns"
        + (" (truncated)" if truncated else "")
        + "."
    )
    first_row = rows[0]
    if not columns or not first_row:
        return lead
    return f"{lead} First row: {_format_row_assignments(columns, first_row)}."


def verify_grounding(
    summary: str,
    columns: tuple[str, ...],
    rows: tuple[tuple[Any, ...], ...],
    *,
    row_count: int | None = None,
    extra_entities: tuple[str, ...] = (),
) -> GroundingReport:
    """Verify numeric and backticked-entity claims in a candidate summary."""

    resolved_row_count = len(rows) if row_count is None else row_count
    allowed_numbers = _allowed_numbers(columns, rows, resolved_row_count)
    allowed_entities = _allowed_entities(columns, rows, extra_entities)
    claims = _extract_numeric_claims(_strip_backtick_spans(summary))
    entities = _extract_entities(summary)

    issues: list[GroundingIssue] = []
    for claim in claims:
        candidates = [claim.value]
        if claim.percent:
            candidates.append(claim.value / Decimal(100))
        if not any(
            _numeric_matches(candidate, allowed, claim.decimals)
            for candidate in candidates
            for allowed in allowed_numbers
        ):
            issues.append(
                GroundingIssue(
                    kind="ungrounded_number",
                    claim=claim.raw,
                    message=(
                        f"numeric claim {claim.raw!r} does not match any returned value, "
                        "row count or column count"
                    ),
                )
            )

    for entity in entities:
        if entity not in allowed_entities:
            issues.append(
                GroundingIssue(
                    kind="ungrounded_entity",
                    claim=entity,
                    message=(
                        f"entity claim {entity!r} does not match any returned column, "
                        "cell value or supplied provenance entity"
                    ),
                )
            )

    passed = not issues
    reason = (
        "all numeric and entity claims are grounded in the returned result"
        if passed
        else f"{len(issues)} ungrounded claim(s) detected; summary dropped"
    )
    return GroundingReport(
        checked=True,
        passed=passed,
        summary_retained=passed,
        numbers_checked=len(claims),
        entities_checked=len(entities),
        issues=tuple(issues),
        reason=reason,
    )


def _summary_column(column: str) -> str:
    return " ".join(column.replace("`", "'").splitlines()).strip() or "column"


def _summary_value(value: Any) -> str:
    text = _display_value(value).replace("`", "'")
    text = " ".join(text.splitlines()).strip()
    if len(text) > MAX_SUMMARY_VALUE_LENGTH:
        return "[long value omitted]"
    return text


def _format_row_assignments(columns: tuple[str, ...], row: tuple[Any, ...]) -> str:
    parts: list[str] = []
    for index, (column, value) in enumerate(zip(columns, row, strict=False)):
        if index >= MAX_SUMMARY_COLUMNS:
            parts.append("…")
            break
        parts.append(f"`{_summary_column(column)}` = {_summary_value(value)}")
    return "; ".join(parts) if parts else "no columns"


def _display_value(value: Any) -> str:
    if value is None:
        return "NULL"
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, Decimal):
        return format(value, "f")
    if isinstance(value, float):
        if math.isfinite(value):
            return format(value, "f").rstrip("0").rstrip(".")
        return str(value)
    if isinstance(value, (datetime, date, time)):
        return value.isoformat()
    if isinstance(value, (bytes, bytearray, memoryview)):
        return bytes(value).hex()
    return str(value)


def _allowed_numbers(
    columns: tuple[str, ...],
    rows: tuple[tuple[Any, ...], ...],
    row_count: int,
) -> set[Decimal]:
    allowed: set[Decimal] = {
        Decimal(row_count),
        Decimal(len(rows)),
        Decimal(len(columns)),
    }
    for row in rows:
        for value in row:
            _collect_numbers(value, allowed)
    return allowed


def _collect_numbers(value: Any, allowed: set[Decimal]) -> None:
    if value is None or isinstance(value, bool):
        return
    if isinstance(value, Decimal):
        if value.is_finite():
            allowed.add(value)
        return
    if isinstance(value, int):
        allowed.add(Decimal(value))
        return
    if isinstance(value, float):
        if math.isfinite(value):
            allowed.add(Decimal(str(value)))
        return
    if isinstance(value, (bytes, bytearray, memoryview)):
        return
    text = value.isoformat() if isinstance(value, (datetime, date, time)) else str(value)
    for claim in _extract_numeric_claims(text):
        allowed.add(claim.value)
        if claim.percent:
            allowed.add(claim.value / Decimal(100))


def _allowed_entities(
    columns: tuple[str, ...],
    rows: tuple[tuple[Any, ...], ...],
    extra_entities: tuple[str, ...],
) -> set[str]:
    entities: set[str] = set(extra_entities)
    for column in columns:
        entities.add(column)
        entities.add(_summary_column(column))
    for row in rows:
        for value in row:
            text = _display_value(value)
            entities.add(text)
            entities.add(_summary_value(value))
    return entities


def _strip_backtick_spans(summary: str) -> str:
    return _BACKTICK_SPAN_PATTERN.sub(" ", summary)


def _extract_entities(summary: str) -> tuple[str, ...]:
    return tuple(match.group(1).strip() for match in _BACKTICK_ENTITY_PATTERN.finditer(summary))


def _extract_numeric_claims(text: str) -> tuple[_NumericClaim, ...]:
    claims: list[_NumericClaim] = []
    for match in _NUMERIC_CLAIM_PATTERN.finditer(text):
        number = match.group("number").replace(",", "")
        sign = "-" if match.group("sign") else ""
        try:
            value = Decimal(f"{sign}{number}")
        except InvalidOperation:
            continue
        decimals = len(number.partition(".")[2]) if "." in number else 0
        raw = match.group(0).strip()
        claims.append(
            _NumericClaim(
                raw=raw,
                value=value,
                decimals=decimals,
                percent=bool(match.group("percent")),
            )
        )
    return tuple(claims)


def _numeric_matches(claim: Decimal, allowed: Decimal, decimals: int) -> bool:
    if claim == allowed:
        return True
    if decimals <= SUMMARY_DIGIT_PLACEHOLDERS:
        quantum = Decimal(1).scaleb(-decimals)
        try:
            if allowed.quantize(quantum, rounding=ROUND_HALF_UP) == claim:
                return True
        except InvalidOperation:
            pass
    tolerance = max(Decimal("1e-9"), abs(allowed) * Decimal("1e-12"))
    return abs(claim - allowed) <= tolerance
