"""Tests for gold SQL validation and line-preserving status updates."""

from pathlib import Path
from typing import Any

import pytest
from themis_core.executor import ExecutionError, ExecutionResult
from themis_core.guardrails import ValidatedSQL
from themis_core.schema import SchemaColumn, SchemaSnapshot, SchemaView
from themis_eval.models import EvalCase, ValidationStatus
from themis_eval.validation import (
    update_validation_statuses,
    validate_case,
    validate_cases,
    validation_statuses,
)

DSN = "postgresql://test/db"


def _snapshot() -> SchemaSnapshot:
    return SchemaSnapshot(
        views=(
            SchemaView(
                name="products",
                comment=None,
                columns=(SchemaColumn("product_id", "integer", True, None),),
            ),
        )
    )


def _case(
    *,
    case_id: str = "case-1",
    gold_sql: list[str] | None = None,
    order_sensitive: bool = False,
) -> EvalCase:
    return EvalCase.model_validate(
        {
            "id": case_id,
            "split": "dev",
            "question": "How many products?",
            "gold_sql": gold_sql or ["SELECT count(*) FROM analytics.products"],
            "difficulty": "easy",
            "order_sensitive": order_sensitive,
        }
    )


def _result(rows: tuple[tuple[Any, ...], ...]) -> ExecutionResult:
    return ExecutionResult(
        columns=("value",),
        rows=rows,
        truncated=False,
        row_count=len(rows),
        elapsed_ms=1.0,
    )


def _scripted_executor(
    outputs: list[ExecutionResult | Exception],
) -> tuple[Any, list[tuple[str, str, int]]]:
    calls: list[tuple[str, str, int]] = []

    def execute(
        dsn: str,
        sql: ValidatedSQL,
        *,
        max_rows: int,
        statement_timeout: Any,
    ) -> ExecutionResult:
        calls.append((dsn, sql.sql, max_rows))
        output = outputs[len(calls) - 1]
        if isinstance(output, Exception):
            raise output
        return output

    return execute, calls


def test_validate_case_executes_each_gold_sql_twice_and_marks_validated() -> None:
    execute, calls = _scripted_executor([_result(((160,),)), _result(((160,),))])

    outcome = validate_case(
        _case(), target_database_url=DSN, execute=execute, schema_snapshot=_snapshot()
    )

    assert outcome.status is ValidationStatus.VALIDATED
    assert outcome.is_valid
    assert outcome.gold_sql_count == 1
    assert calls == [
        (DSN, "SELECT COUNT(*) FROM analytics.products LIMIT 10000", 10_000),
        (DSN, "SELECT COUNT(*) FROM analytics.products LIMIT 10000", 10_000),
    ]


def test_validate_case_requires_identical_strict_results() -> None:
    execute, _ = _scripted_executor([_result(((160,),)), _result(((161,),))])

    outcome = validate_case(
        _case(), target_database_url=DSN, execute=execute, schema_snapshot=_snapshot()
    )

    assert outcome.status is ValidationStatus.INVALID
    assert "different results" in outcome.message


def test_validate_case_checks_every_gold_statement() -> None:
    execute, calls = _scripted_executor(
        [
            _result(((1,),)),
            _result(((1,),)),
            _result(((2,),)),
            _result(((2,),)),
        ]
    )

    outcome = validate_case(
        _case(gold_sql=["SELECT 1", "SELECT 2"]),
        target_database_url=DSN,
        execute=execute,
        schema_snapshot=_snapshot(),
    )

    assert outcome.status is ValidationStatus.VALIDATED
    assert [call[1] for call in calls] == [
        "SELECT 1 LIMIT 10000",
        "SELECT 1 LIMIT 10000",
        "SELECT 2 LIMIT 10000",
        "SELECT 2 LIMIT 10000",
    ]


def test_validate_case_reports_execution_failures() -> None:
    execute, _ = _scripted_executor([ExecutionError("relation does not exist")])

    outcome = validate_case(
        _case(), target_database_url=DSN, execute=execute, schema_snapshot=_snapshot()
    )

    assert outcome.status is ValidationStatus.INVALID
    assert "first run failed" in outcome.message
    assert "relation does not exist" in outcome.message


def test_validate_case_rejects_truncated_results() -> None:
    truncated = ExecutionResult(
        columns=("value",),
        rows=((1,),),
        truncated=True,
        row_count=1,
        elapsed_ms=1.0,
    )
    execute, _ = _scripted_executor([truncated])

    outcome = validate_case(
        _case(), target_database_url=DSN, execute=execute, schema_snapshot=_snapshot()
    )

    assert outcome.status is ValidationStatus.INVALID
    assert "truncated" in outcome.message


def test_validate_case_honors_order_sensitivity() -> None:
    ordered_case = _case(order_sensitive=True)
    unordered_execute, _ = _scripted_executor([_result(((1,), (2,))), _result(((2,), (1,)))])
    ordered_execute, _ = _scripted_executor([_result(((1,), (2,))), _result(((2,), (1,)))])

    unordered = validate_case(
        _case(order_sensitive=False),
        target_database_url=DSN,
        execute=unordered_execute,
        schema_snapshot=_snapshot(),
    )
    ordered = validate_case(
        ordered_case, target_database_url=DSN, execute=ordered_execute, schema_snapshot=_snapshot()
    )

    assert unordered.status is ValidationStatus.VALIDATED
    assert ordered.status is ValidationStatus.INVALID


def test_validate_cases_and_status_mapping_preserve_order() -> None:
    execute, _ = _scripted_executor(
        [
            _result(((1,),)),
            _result(((1,),)),
            _result(((2,),)),
            _result(((3,),)),
        ]
    )
    cases = [_case(case_id="a"), _case(case_id="b")]

    outcomes = validate_cases(
        cases, target_database_url=DSN, execute=execute, schema_snapshot=_snapshot()
    )

    assert [outcome.case_id for outcome in outcomes] == ["a", "b"]
    assert validation_statuses(outcomes) == {
        "a": ValidationStatus.VALIDATED,
        "b": ValidationStatus.INVALID,
    }
    with pytest.raises(ValueError, match="duplicate validation outcome"):
        validation_statuses([outcomes[0], outcomes[0]])


def test_update_validation_statuses_is_line_preserving(tmp_path: Path) -> None:
    path = tmp_path / "cases.yaml"
    original = (
        "cases:\n"
        "  - id: alpha\n"
        "    split: dev\n"
        "    question: A\n"
        '    gold_sql: ["SELECT 1"]\n'
        "    difficulty: easy\n"
        "    validation_status: unvalidated  # keep this comment\n"
        "\n"
        "  - id: beta\n"
        "    split: dev\n"
        "    question: B\n"
        '    gold_sql: ["SELECT 2"]\n'
        "    difficulty: hard\n"
        "    validation_status: unvalidated\n"
    )
    path.write_text(original, encoding="utf-8")

    update_validation_statuses(
        path,
        {
            "alpha": ValidationStatus.VALIDATED,
            "beta": ValidationStatus.INVALID,
        },
    )

    updated = path.read_text(encoding="utf-8")
    assert updated == original.replace(
        "validation_status: unvalidated  # keep this comment",
        "validation_status: validated  # keep this comment",
    ).replace(
        "validation_status: unvalidated\n",
        "validation_status: invalid\n",
    )


def test_update_validation_statuses_rejects_unknown_and_missing_keys(
    tmp_path: Path,
) -> None:
    path = tmp_path / "cases.yaml"
    path.write_text(
        "cases:\n"
        "  - id: alpha\n"
        "    split: dev\n"
        "    question: A\n"
        '    gold_sql: ["SELECT 1"]\n'
        "    difficulty: easy\n"
        "    validation_status: unvalidated\n",
        encoding="utf-8",
    )

    with pytest.raises(ValueError, match="unknown case id"):
        update_validation_statuses(path, {"missing": ValidationStatus.VALIDATED})

    no_status = tmp_path / "no_status.yaml"
    no_status.write_text(
        "cases:\n"
        "  - id: alpha\n"
        "    split: dev\n"
        "    question: A\n"
        '    gold_sql: ["SELECT 1"]\n'
        "    difficulty: easy\n",
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="without a validation_status line"):
        update_validation_statuses(no_status, {"alpha": ValidationStatus.VALIDATED})


def test_validation_uses_validation_row_cap_for_limit_injection() -> None:
    execute, calls = _scripted_executor([_result(((160,),)), _result(((160,),))])

    outcome = validate_case(
        _case(),
        target_database_url=DSN,
        execute=execute,
        max_rows=50,
        schema_snapshot=_snapshot(),
    )

    assert outcome.status is ValidationStatus.VALIDATED
    assert calls[0][1].endswith("LIMIT 50")
    assert calls[0][2] == 50


def test_validation_rejects_gold_sql_failing_guardrails_without_executing() -> None:
    execute, calls = _scripted_executor([_result(((1,),))])

    outcome = validate_case(
        _case(gold_sql=["DELETE FROM analytics.products"]),
        target_database_url=DSN,
        execute=execute,
        schema_snapshot=_snapshot(),
    )

    assert outcome.status is ValidationStatus.INVALID
    assert "rejected by guardrails" in outcome.message
    assert calls == []
