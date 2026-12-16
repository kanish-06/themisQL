import datetime as dt
from decimal import Decimal
from typing import Any

import pytest
from fastapi.testclient import TestClient
from themis_api.ask import get_c0_runner, get_llm_client, get_pipeline_runner
from themis_api.config import Settings, get_settings
from themis_api.main import create_app
from themis_core.config import C0_CONFIG
from themis_core.executor import ExecutionError
from themis_core.guardrails import (
    CheckStatus,
    GuardrailCheck,
    GuardrailRejection,
    GuardrailRejectionCode,
    GuardrailReport,
)
from themis_core.pipeline import PipelineResult, PipelineStatus
from themis_llm import LLMConfigurationError, LLMHTTPError, LLMRequest, LLMResponse


class _UnusedLLM:
    def generate(self, request: LLMRequest) -> LLMResponse:
        raise AssertionError("LLM should not be called in endpoint tests")


def _pipeline_result(
    *,
    status: PipelineStatus = PipelineStatus.ANSWERED,
    sql: str | None = "SELECT count(*) FROM analytics.products",
    report: GuardrailReport | None = None,
    error: str | None = None,
    error_code: str | None = None,
) -> PipelineResult:
    has_rows = status is PipelineStatus.ANSWERED and sql is not None
    rows = ((Decimal("12.34"), dt.date(2024, 1, 2)),) if has_rows else ()
    return PipelineResult(
        question="How many products are there?",
        status=status,
        sql=sql,
        tables_used=("analytics.products",),
        assumptions=("products means the curated view",),
        columns=("total", "day") if has_rows else (),
        rows=rows,
        truncated=False,
        row_count=len(rows),
        llm_latency_ms=10.0,
        execution_latency_ms=3.0 if has_rows else None,
        total_latency_ms=15.0,
        schema_fingerprint="f" * 64,
        prompt_hash="p" * 64,
        model="test-model",
        base_url_host="llm.example",
        config=C0_CONFIG,
        statement_timeout="3s",
        max_rows=200,
        validated_sql=sql,
        guardrail_report=report,
        error=error,
        error_code=error_code,
    )


def _client_with(
    *,
    runner: Any = None,
) -> TestClient:
    app = create_app()
    settings = Settings.model_validate(
        {
            "TARGET_DATABASE_URL": "postgresql://ask_readonly@localhost/themis_target",
            "APP_DATABASE_URL": "postgresql://app@localhost/themis_app",
        }
    )
    app.dependency_overrides[get_settings] = lambda: settings
    app.dependency_overrides[get_pipeline_runner] = lambda: (
        runner or (lambda *a, **k: _pipeline_result())
    )
    app.dependency_overrides[get_llm_client] = lambda: _UnusedLLM()
    return TestClient(app)


def test_ask_returns_sql_rows_latency_and_provenance() -> None:
    client = _client_with()

    response = client.post("/ask", json={"question": "How many products are there?"})

    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "answered"
    assert body["sql"] == "SELECT count(*) FROM analytics.products"
    assert body["rows"] == [["12.34", "2024-01-02"]]
    assert body["row_count"] == 1
    assert body["truncated"] is False
    assert body["latency_ms"] == 15.0
    assert body["llm_latency_ms"] == 10.0
    assert body["execution_latency_ms"] == 3.0
    assert body["tables_used"] == ["analytics.products"]
    assert body["provenance"] == {
        "config": "c0",
        "schema_mode": "full_ddl",
        "schema_fingerprint": "f" * 64,
        "prompt_hash": "p" * 64,
        "model": "test-model",
        "base_url_host": "llm.example",
        "statement_timeout": "3s",
        "max_rows": 200,
        "guardrail_report": None,
        "row_encoding": "decimal_as_string_dates_iso8601",
        "executor_safety": "ast_guardrail_validated_readonly",
    }


def test_ask_reports_needs_clarification() -> None:
    client = _client_with(
        runner=lambda *a, **k: _pipeline_result(status=PipelineStatus.NEEDS_CLARIFICATION, sql=None)
    )

    response = client.post("/ask", json={"question": "Tell me about the business"})

    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "needs_clarification"
    assert body["sql"] is None
    assert body["rows"] == []


def test_ask_maps_timeout_to_504() -> None:
    def runner(*args: Any, **kwargs: Any) -> PipelineResult:
        raise ExecutionError("canceling statement due to statement timeout", timed_out=True)

    response = _client_with(runner=runner).post("/ask", json={"question": "q"})

    assert response.status_code == 504
    body = response.json()
    assert body["status"] == "error"
    assert body["error_code"] == "statement_timeout"
    assert body["error"] == "The query exceeded the statement timeout."


def test_ask_maps_llm_http_error_to_502() -> None:
    def runner(*args: Any, **kwargs: Any) -> PipelineResult:
        raise LLMHTTPError("rate limited", status_code=429, attempts=3)

    response = _client_with(runner=runner).post("/ask", json={"question": "q"})

    assert response.status_code == 502
    body = response.json()
    assert body["status"] == "error"
    assert body["error_code"] == "llm_http_error"


def test_ask_maps_execution_error_to_400() -> None:
    def runner(*args: Any, **kwargs: Any) -> PipelineResult:
        raise ExecutionError("column does not exist")

    response = _client_with(runner=runner).post("/ask", json={"question": "q"})

    assert response.status_code == 400
    assert response.json()["error_code"] == "execution_error"


@pytest.mark.parametrize("payload", [{}, {"question": ""}, {"question": "   "}])
def test_ask_rejects_invalid_requests(payload: dict[str, str]) -> None:
    response = _client_with().post("/ask", json=payload)

    assert response.status_code == 422


def test_ask_maps_missing_llm_configuration_to_structured_503() -> None:
    app = create_app()
    settings = Settings.model_validate(
        {
            "TARGET_DATABASE_URL": "postgresql://ask_readonly@localhost/themis_target",
            "APP_DATABASE_URL": "postgresql://app@localhost/themis_app",
        }
    )

    def missing_client() -> Any:
        raise LLMConfigurationError("LLM_BASE_URL is required")

    app.dependency_overrides[get_settings] = lambda: settings
    app.dependency_overrides[get_c0_runner] = lambda: lambda *a, **k: _pipeline_result()
    app.dependency_overrides[get_llm_client] = missing_client

    response = TestClient(app).post("/ask", json={"question": "q"})

    assert response.status_code == 503
    body = response.json()
    assert body["status"] == "error"
    assert body["error_code"] == "llm_not_configured"
    assert body["question"] is None


def test_ask_returns_structured_rejected_unsafe_with_guardrail_provenance() -> None:
    report = GuardrailReport(
        checks=(
            GuardrailCheck(
                "function_policy",
                CheckStatus.FAIL,
                "forbidden function: pg_sleep",
            ),
        ),
    )
    client = _client_with(
        runner=lambda *a, **k: _pipeline_result(
            status=PipelineStatus.REJECTED_UNSAFE,
            sql="SELECT pg_sleep(5) FROM analytics.products",
            report=report,
            error="forbidden function: pg_sleep",
            error_code="forbidden_function",
        )
    )

    response = client.post("/ask", json={"question": "sleep"})

    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "rejected_unsafe"
    assert body["error_code"] == "forbidden_function"
    assert body["error"] == "forbidden function: pg_sleep"
    assert body["rows"] == []
    assert body["provenance"]["guardrail_report"]["checks"][0] == {
        "name": "function_policy",
        "status": "fail",
        "detail": "forbidden function: pg_sleep",
    }


def test_ask_maps_direct_guardrail_rejection_to_400() -> None:
    def runner(*args: Any, **kwargs: Any) -> PipelineResult:
        raise GuardrailRejection(
            GuardrailRejectionCode.FORBIDDEN_FUNCTION,
            "forbidden function: pg_sleep",
        )

    response = _client_with(runner=runner).post("/ask", json={"question": "q"})

    assert response.status_code == 400
    body = response.json()
    assert body["status"] == "error"
    assert body["error_code"] == "forbidden_function"
