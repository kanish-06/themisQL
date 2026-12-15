from dataclasses import dataclass
from typing import Any

import pytest
from themis_core.executor import ExecutionResult
from themis_core.guardrails import ValidatedSQL
from themis_core.pipeline import PipelineStatus, run_c0
from themis_core.role_settings import StatementTimeout
from themis_core.schema import (
    SchemaColumn,
    SchemaSnapshot,
    SchemaView,
    schema_fingerprint,
)
from themis_llm import LLMRequest, LLMResponse


class _FakeLLM:
    model = "test-model"
    base_url_host = "llm.example"

    def __init__(self, response: LLMResponse) -> None:
        self._response = response
        self.requests: list[LLMRequest] = []

    def generate(self, request: LLMRequest) -> LLMResponse:
        self.requests.append(request)
        return self._response


@dataclass
class _Executor:
    result: ExecutionResult
    calls: list[tuple[str, ValidatedSQL, int, StatementTimeout]]

    def __init__(self, result: ExecutionResult) -> None:
        self.result = result
        self.calls = []

    def __call__(
        self,
        dsn: str,
        sql: ValidatedSQL,
        *,
        max_rows: int,
        statement_timeout: StatementTimeout,
    ) -> ExecutionResult:
        self.calls.append((dsn, sql, max_rows, statement_timeout))
        return self.result


def _snapshot() -> SchemaSnapshot:
    return SchemaSnapshot(
        views=(
            SchemaView(
                name="products",
                comment="Curated products",
                columns=(
                    SchemaColumn(
                        name="product_id",
                        data_type="integer",
                        not_null=True,
                        comment=None,
                    ),
                ),
            ),
        )
    )


def _execution() -> ExecutionResult:
    return ExecutionResult(
        columns=("product_count",),
        rows=((160,),),
        truncated=False,
        row_count=1,
        elapsed_ms=4.2,
    )


def test_run_c0_executes_generated_sql_and_records_provenance() -> None:
    response = LLMResponse(
        sql="SELECT count(*) FROM analytics.products",
        tables_used=["analytics.products"],
        assumptions=["products means the curated view"],
    )
    llm = _FakeLLM(response)
    executor = _Executor(_execution())
    timeout = StatementTimeout(raw="3s", seconds=3.0)
    schema = _snapshot()

    result = run_c0(
        "How many products are there?",
        target_database_url="postgresql://test/db",
        llm_client=llm,
        max_rows=50,
        statement_timeout=timeout,
        schema_snapshot=schema,
        execute=executor,
    )

    assert result.status is PipelineStatus.ANSWERED
    assert result.sql == "SELECT COUNT(*) FROM analytics.products LIMIT 50"
    assert result.validated_sql == result.sql
    assert result.guardrail_report is not None
    assert result.guardrail_report.effective_limit == 50
    assert result.rows == ((160,),)
    assert result.row_count == 1
    assert result.truncated is False
    assert result.execution_latency_ms == 4.2
    assert result.max_rows == 50
    assert result.statement_timeout == "3s"
    assert result.model == "test-model"
    assert result.base_url_host == "llm.example"
    assert result.schema_fingerprint == schema_fingerprint(schema)
    assert len(result.prompt_hash) == 64
    assert len(llm.requests) == 1
    assert "How many products are there?" in llm.requests[0].user_prompt
    assert len(executor.calls) == 1
    dsn, validated, max_rows, used_timeout = executor.calls[0]
    assert dsn == "postgresql://test/db"
    assert isinstance(validated, ValidatedSQL)
    assert validated.sql == result.sql
    assert max_rows == 50
    assert used_timeout == timeout


def test_run_c0_returns_clarification_without_executing() -> None:
    llm = _FakeLLM(LLMResponse(sql=None, tables_used=[], assumptions=["question is ambiguous"]))
    executor = _Executor(_execution())

    result = run_c0(
        "Tell me about the business",
        target_database_url="postgresql://test/db",
        llm_client=llm,
        statement_timeout=StatementTimeout(raw="3s", seconds=3.0),
        schema_snapshot=_snapshot(),
        execute=executor,
    )

    assert result.status is PipelineStatus.NEEDS_CLARIFICATION
    assert result.sql is None
    assert result.rows == ()
    assert result.execution_latency_ms is None
    assert executor.calls == []


def test_prompt_hash_is_stable_for_the_same_question_and_schema() -> None:
    response = LLMResponse(sql="SELECT 1", tables_used=[], assumptions=[])
    llm = _FakeLLM(response)
    executor = _Executor(_execution())
    kwargs: dict[str, Any] = {
        "target_database_url": "postgresql://test/db",
        "llm_client": llm,
        "statement_timeout": StatementTimeout(raw="3s", seconds=3.0),
        "schema_snapshot": _snapshot(),
        "execute": executor,
    }

    first = run_c0("same question", **kwargs)
    second = run_c0("same question", **kwargs)

    assert first.prompt_hash == second.prompt_hash


def test_empty_question_is_rejected() -> None:
    with pytest.raises(ValueError, match="question"):
        run_c0(
            "  ",
            target_database_url="postgresql://test/db",
            llm_client=_FakeLLM(LLMResponse(sql=None, tables_used=[], assumptions=[])),
            schema_snapshot=_snapshot(),
        )


def test_run_c0_rejects_unsafe_sql_without_executing() -> None:
    response = LLMResponse(
        sql="DELETE FROM analytics.products",
        tables_used=[],
        assumptions=[],
    )
    executor = _Executor(_execution())
    schema = _snapshot()

    result = run_c0(
        "Delete all products",
        target_database_url="postgresql://test/db",
        llm_client=_FakeLLM(response),
        max_rows=50,
        statement_timeout=StatementTimeout(raw="3s", seconds=3.0),
        schema_snapshot=schema,
        execute=executor,
    )

    assert result.status is PipelineStatus.REJECTED_UNSAFE
    assert result.validated_sql is None
    assert result.sql == response.sql
    assert result.error_code == "forbidden_statement"
    assert result.error is not None and "SELECT" in result.error
    assert result.guardrail_report is not None
    assert any(check.status.value == "fail" for check in result.guardrail_report.checks)
    assert result.rows == ()
    assert result.execution_latency_ms is None
    assert executor.calls == []


def test_run_c0_rejects_unknown_identifier_before_execution() -> None:
    response = LLMResponse(
        sql="SELECT nonexistent FROM analytics.products",
        tables_used=[],
        assumptions=[],
    )
    executor = _Executor(_execution())
    schema = _snapshot()

    result = run_c0(
        "Show missing column",
        target_database_url="postgresql://test/db",
        llm_client=_FakeLLM(response),
        statement_timeout=StatementTimeout(raw="3s", seconds=3.0),
        schema_snapshot=schema,
        execute=executor,
    )

    assert result.status is PipelineStatus.REJECTED_UNSAFE
    assert result.error_code == "unknown_identifier"
    assert executor.calls == []
