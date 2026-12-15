"""Gold SQL validation against the seeded read-only analytics views.

Validation executes every gold statement twice in independent read-only
transactions. A case is valid only when both runs execute cleanly, return
untruncated results and agree under the strict comparator for that case
(``order_sensitive`` and ``numeric_tolerance`` are honored).

The ``--write`` CLI path uses :func:`update_validation_statuses`, a small
line-preserving YAML rewrite. It only replaces the value of existing
``validation_status`` keys so comments, ordering and block formatting survive.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml
from themis_core.executor import ExecutionResult, execute_readonly
from themis_core.guardrails import (
    GuardrailRejection,
    ValidatedSQL,
    validate_sql,
)
from themis_core.role_settings import StatementTimeout
from themis_core.schema import SchemaSnapshot, introspect_analytics

from themis_eval.comparator import ResultSet, compare_results
from themis_eval.models import EvalCase, ValidationStatus

DEFAULT_VALIDATION_MAX_ROWS = 10_000

ExecuteGoldSql = Callable[..., ExecutionResult]

_CASE_ID_RE = re.compile(r"^(?P<indent>[ \t]*)-[ \t]+id:[ \t]*(?P<id>.*?)[ \t]*$")
_STATUS_RE = re.compile(
    r"^(?P<prefix>[ \t]*validation_status:[ \t]*)(?P<value>[^#\r\n]*?)(?P<suffix>[ \t]*(?:#.*)?)$"
)


@dataclass(frozen=True, slots=True)
class ValidationOutcome:
    """Validation verdict for one benchmark case."""

    case_id: str
    status: ValidationStatus
    message: str = ""
    gold_sql_count: int = 0

    @property
    def is_valid(self) -> bool:
        """Return true only when every gold statement validated cleanly."""

        return self.status is ValidationStatus.VALIDATED


def validate_case(
    case: EvalCase,
    *,
    target_database_url: str,
    execute: ExecuteGoldSql = execute_readonly,
    max_rows: int = DEFAULT_VALIDATION_MAX_ROWS,
    statement_timeout: StatementTimeout | str | None = None,
    schema_snapshot: SchemaSnapshot | None = None,
) -> ValidationOutcome:
    """Execute every guardrail-validated gold SQL twice and compare results."""

    if max_rows < 1:
        raise ValueError("max_rows must be at least 1")
    snapshot = schema_snapshot or introspect_analytics(target_database_url)

    for index, sql in enumerate(case.gold_sql, start=1):
        try:
            validated = validate_sql(sql, snapshot, max_rows=max_rows)
        except GuardrailRejection as exc:
            return _invalid(case, index, "gold SQL rejected by guardrails", exc)

        try:
            first = _execute_once(
                execute,
                target_database_url,
                validated,
                max_rows=max_rows,
                statement_timeout=statement_timeout,
            )
        except Exception as exc:
            return _invalid(case, index, "first run failed", exc)

        if first.truncated:
            return ValidationOutcome(
                case_id=case.id,
                status=ValidationStatus.INVALID,
                message=(
                    f"gold_sql[{index}] first run was truncated at max_rows={max_rows}; "
                    "raise --max-rows to validate the full result"
                ),
                gold_sql_count=len(case.gold_sql),
            )

        try:
            second = _execute_once(
                execute,
                target_database_url,
                validated,
                max_rows=max_rows,
                statement_timeout=statement_timeout,
            )
        except Exception as exc:
            return _invalid(case, index, "second run failed", exc)

        if second.truncated:
            return ValidationOutcome(
                case_id=case.id,
                status=ValidationStatus.INVALID,
                message=(
                    f"gold_sql[{index}] second run was truncated at max_rows={max_rows}; "
                    "raise --max-rows to validate the full result"
                ),
                gold_sql_count=len(case.gold_sql),
            )

        comparison = compare_results(
            _result_set(first),
            _result_set(second),
            order_sensitive=case.order_sensitive,
            numeric_tolerance=case.numeric_tolerance,
        )
        if not comparison.strict_match:
            return ValidationOutcome(
                case_id=case.id,
                status=ValidationStatus.INVALID,
                message=(
                    f"gold_sql[{index}] returned different results across two runs "
                    "(strict comparison failed)"
                ),
                gold_sql_count=len(case.gold_sql),
            )

    return ValidationOutcome(
        case_id=case.id,
        status=ValidationStatus.VALIDATED,
        message="all gold SQL executed cleanly and matched across two runs",
        gold_sql_count=len(case.gold_sql),
    )


def validate_cases(
    cases: Sequence[EvalCase],
    *,
    target_database_url: str,
    execute: ExecuteGoldSql = execute_readonly,
    max_rows: int = DEFAULT_VALIDATION_MAX_ROWS,
    statement_timeout: StatementTimeout | str | None = None,
    schema_snapshot: SchemaSnapshot | None = None,
) -> tuple[ValidationOutcome, ...]:
    """Validate every case, preserving input order."""

    snapshot = schema_snapshot or introspect_analytics(target_database_url)
    return tuple(
        validate_case(
            case,
            target_database_url=target_database_url,
            execute=execute,
            max_rows=max_rows,
            statement_timeout=statement_timeout,
            schema_snapshot=snapshot,
        )
        for case in cases
    )


def validation_statuses(
    outcomes: Sequence[ValidationOutcome],
) -> dict[str, ValidationStatus]:
    """Map case ids to their validated/invalid status, rejecting duplicates."""

    statuses: dict[str, ValidationStatus] = {}
    for outcome in outcomes:
        if outcome.case_id in statuses:
            raise ValueError(f"duplicate validation outcome for case {outcome.case_id!r}")
        statuses[outcome.case_id] = outcome.status
    return statuses


def update_validation_statuses(
    path: Path,
    statuses: Mapping[str, ValidationStatus | str],
) -> None:
    """Replace existing ``validation_status`` values in a case file.

    The rewrite is line-preserving: only the scalar value changes. Indentation,
    key order, comments and all other lines are copied verbatim. Missing case
    ids or cases without a ``validation_status`` key raise ``ValueError``.
    """

    target = Path(path)
    normalized: dict[str, str] = {}
    for case_id, status in statuses.items():
        normalized[case_id] = ValidationStatus(status).value

    lines = target.read_text(encoding="utf-8").splitlines(keepends=True)
    rewritten: list[str] = []
    current_id: str | None = None
    seen_ids: set[str] = set()
    updated_ids: set[str] = set()

    for line in lines:
        body = line.rstrip("\r\n")
        newline = line[len(body) :]

        case_match = _CASE_ID_RE.match(body)
        if case_match is not None:
            raw_id = case_match.group("id")
            parsed_id: Any = yaml.safe_load(raw_id)
            if not isinstance(parsed_id, str) or not parsed_id:
                raise ValueError(f"{target}: could not parse case id from {body!r}")
            current_id = parsed_id
            seen_ids.add(parsed_id)
            rewritten.append(line)
            continue

        status_match = _STATUS_RE.match(body)
        if status_match is not None and current_id is not None:
            if current_id not in normalized:
                rewritten.append(line)
                continue
            body = (
                f"{status_match.group('prefix')}{normalized[current_id]}"
                f"{status_match.group('suffix')}"
            )
            updated_ids.add(current_id)
            rewritten.append(body + newline)
            continue

        rewritten.append(line)

    unknown = set(normalized) - seen_ids
    if unknown:
        raise ValueError(f"{target}: unknown case id(s): {', '.join(sorted(unknown))}")
    missing_status = set(normalized) - updated_ids
    if missing_status:
        raise ValueError(
            f"{target}: case(s) without a validation_status line: "
            f"{', '.join(sorted(missing_status))}"
        )

    target.write_text("".join(rewritten), encoding="utf-8")


def _execute_once(
    execute: ExecuteGoldSql,
    target_database_url: str,
    query: ValidatedSQL,
    *,
    max_rows: int,
    statement_timeout: StatementTimeout | str | None,
) -> ExecutionResult:
    return execute(
        target_database_url,
        query,
        max_rows=max_rows,
        statement_timeout=statement_timeout,
    )


def _result_set(result: ExecutionResult) -> ResultSet:
    return ResultSet.from_rows(result.columns, result.rows)


def _invalid(
    case: EvalCase,
    index: int,
    phase: str,
    exc: Exception,
) -> ValidationOutcome:
    detail = str(exc).strip().splitlines()[0] if str(exc).strip() else type(exc).__name__
    return ValidationOutcome(
        case_id=case.id,
        status=ValidationStatus.INVALID,
        message=f"gold_sql[{index}] {phase}: {detail[:500]}",
        gold_sql_count=len(case.gold_sql),
    )
