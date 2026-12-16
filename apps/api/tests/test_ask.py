import datetime as dt
import json
from dataclasses import replace
from decimal import Decimal
from typing import Any

import pytest
from fastapi.testclient import TestClient
from themis_api.ask import get_c0_runner, get_llm_client, get_pipeline_runner
from themis_api.audit_api import get_audit_store
from themis_api.config import Settings, get_settings
from themis_api.main import create_app, get_audit_store_dependency
from themis_core.config import C0_CONFIG, C2_CONFIG
from themis_core.executor import ExecutionError
from themis_core.guardrails import (
    CheckStatus,
    GuardrailCheck,
    GuardrailRejection,
    GuardrailRejectionCode,
    GuardrailReport,
)
from themis_core.orchestration.attempts import AttemptRecord
from themis_core.orchestration.audit import (
    AuditOutcomeRecord,
    AuditRecord,
    AuditRequestRecord,
)
from themis_core.orchestration.state_machine import RunState
from themis_core.pipeline import PipelineResult, PipelineStatus
from themis_core.presenter import build_answer_payload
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
    audit_store: Any = None,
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
    if audit_store is not None:
        app.dependency_overrides[get_audit_store_dependency] = lambda: audit_store
        app.dependency_overrides[get_audit_store] = lambda: audit_store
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
        "config": "C0",
        "schema_mode": "full_ddl",
        "schema_fingerprint": "f" * 64,
        "prompt_hash": "p" * 64,
        "model": "test-model",
        "base_url_host": "llm.example",
        "statement_timeout": "3s",
        "max_rows": 200,
        "validated_sql": "SELECT count(*) FROM analytics.products",
        "tables_used": ["analytics.products"],
        "metric_bindings": None,
        "assumptions": ["products means the curated view"],
        "warnings": [],
        "explain_summary": None,
        "attempts_used": 0,
        "audit_id": None,
        "replay_endpoint": None,
        "guardrail_report": None,
        "row_encoding": "decimal_as_string_dates_iso8601",
        "executor_safety": "ast_guardrail_validated_readonly",
    }
    assert body["summary"] is None
    assert body["grounding"] is None
    assert body["clarification"] is None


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


def test_ask_selects_config_preset_for_ui() -> None:
    seen: dict[str, Any] = {}

    def runner(*args: Any, **kwargs: Any) -> PipelineResult:
        seen["config"] = kwargs["config"]
        return replace(_pipeline_result(), config=kwargs["config"])

    response = _client_with(runner=runner).post(
        "/ask",
        json={"question": "q", "config": "C2"},
    )

    assert response.status_code == 200
    assert seen["config"] == C2_CONFIG
    assert response.json()["provenance"]["config"] == "C2"


def test_ask_requires_valid_config_preset() -> None:
    response = _client_with().post("/ask", json={"question": "q", "config": "c9"})

    assert response.status_code == 422


def test_cors_allows_local_nextjs_origin() -> None:
    origin = "http://localhost:3000"
    response = _client_with().options(
        "/ask",
        headers={
            "Origin": origin,
            "Access-Control-Request-Method": "POST",
            "Access-Control-Request-Headers": "content-type",
        },
    )

    assert response.status_code == 200
    assert response.headers["access-control-allow-origin"] == origin


class _StaticAuditStore:
    def __init__(self, record: AuditRecord | None) -> None:
        self._record = record

    def get(self, request_id: str) -> AuditRecord | None:
        if self._record is not None and self._record.request.request_id == request_id:
            return self._record
        return None

    def list_events(self, request_id: str) -> tuple[Any, ...]:
        return ()


def _stored_audit_record(*, with_payload: bool = True) -> AuditRecord:
    request_id = "00000000-0000-0000-0000-000000000222"
    request = AuditRequestRecord(
        request_id=request_id,
        question="What was revenue?",
        config={
            "schema_mode": "pruned",
            "glossary": True,
            "repair": False,
            "cost_gate": False,
        },
        schema_mode="pruned",
        schema_fingerprint="f" * 64,
        prompt_hash="p" * 64,
        model="test-model",
        base_url_host="llm.example",
        statement_timeout="3s",
        max_rows=200,
    )
    attempt = AttemptRecord(
        request_id=request_id,
        attempt_number=1,
        prompt_hash="p" * 64,
        raw_sql="SELECT SUM(amount) FROM analytics.orders",
        validated_sql="SELECT SUM(amount) FROM analytics.orders LIMIT 200",
        guardrail_report={"passed": True},
    )
    payload = (
        build_answer_payload(
            request_id=request_id,
            question=request.question,
            status="answered",
            terminal_state="done",
            sql=attempt.raw_sql,
            validated_sql=attempt.validated_sql,
            tables_used=("analytics.orders",),
            assumptions=("revenue means gross revenue",),
            columns=("gross_revenue",),
            rows=((Decimal("1234.50"),),),
            row_count=1,
            truncated=False,
            total_latency_ms=15.0,
            llm_latency_ms=10.0,
            execution_latency_ms=3.0,
            warnings=(),
            error=None,
            error_code=None,
            summary="The query returned 1 row: `gross_revenue` = 1234.50.",
            grounding={"checked": True, "passed": True, "summary_retained": True},
            metric_bindings={
                "metrics": [
                    {
                        "id": "gross_revenue",
                        "name": "Gross Revenue",
                        "match_type": "exact",
                        "matched_term": "revenue",
                        "status": "certified",
                        "description": "Revenue before returns",
                        "grain": "order",
                        "expression": "SUM(orders.amount)",
                        "canonical_filters": [],
                        "allowed_dimensions": [],
                        "caveats": None,
                    }
                ],
                "entities": [],
                "ambiguities": [],
                "required_filters": [],
                "default_exclusions": [],
                "join_grain": "order",
                "top_k_examples": [],
            },
            explain_summary={"total_cost": 1.2, "risk": "green"},
            attempts_used=1,
            config=C2_CONFIG,
            clarification=None,
        )
        if with_payload
        else None
    )
    outcome = AuditOutcomeRecord(
        request_id=request_id,
        terminal_state=RunState.DONE,
        status="answered",
        warnings=(),
        row_count=1,
        truncated=False,
        columns=("gross_revenue",),
        explain_summary={"total_cost": 1.2, "risk": "green"},
        answer_payload=payload,
    )
    return AuditRecord(
        request=request,
        events=(),
        attempts=(attempt,),
        outcome=outcome,
    )


def test_get_ask_returns_persisted_typed_payload() -> None:
    record = _stored_audit_record()
    client = _client_with(audit_store=_StaticAuditStore(record))

    response = client.get(f"/ask/{record.request.request_id}")

    assert response.status_code == 200
    body = response.json()
    assert body["summary"] == "The query returned 1 row: `gross_revenue` = 1234.50."
    assert body["grounding"]["passed"] is True
    assert body["rows"] == [["1234.50"]]
    assert body["provenance"]["config"] == "C2"
    assert body["provenance"]["audit_id"] == record.request.request_id
    assert body["provenance"]["replay_endpoint"] == f"/ask/{record.request.request_id}/replay"
    assert body["provenance"]["metric_bindings"]["metrics"][0]["id"] == "gross_revenue"
    assert body["provenance"]["explain_summary"] == {"total_cost": 1.2, "risk": "green"}
    assert (
        body["provenance"]["validated_sql"] == "SELECT SUM(amount) FROM analytics.orders LIMIT 200"
    )
    assert body["attempts"][0]["validated_sql"] == (
        "SELECT SUM(amount) FROM analytics.orders LIMIT 200"
    )


def test_get_ask_handles_legacy_null_answer_payload() -> None:
    record = _stored_audit_record(with_payload=False)
    client = _client_with(audit_store=_StaticAuditStore(record))

    response = client.get(f"/ask/{record.request.request_id}")

    assert response.status_code == 200
    body = response.json()
    assert body["summary"] is None
    assert body["grounding"] is None
    assert body["rows"] == []
    assert body["columns"] == ["gross_revenue"]
    assert body["sql"] == "SELECT SUM(amount) FROM analytics.orders LIMIT 200"
    assert body["provenance"]["config"] == "C2"
    assert body["provenance"]["validated_sql"] == (
        "SELECT SUM(amount) FROM analytics.orders LIMIT 200"
    )


def test_get_ask_returns_404_for_unknown_request() -> None:
    client = _client_with(audit_store=_StaticAuditStore(None))

    response = client.get("/ask/00000000-0000-0000-0000-000000000999")

    assert response.status_code == 404


def test_ask_stream_publishes_full_typed_result_payload() -> None:
    def runner(*args: Any, **kwargs: Any) -> PipelineResult:
        return replace(
            _pipeline_result(),
            request_id=kwargs["request_id"],
            terminal_state=RunState.DONE,
            summary="The query returned 1 row: `total` = 12.34.",
            grounding={"checked": True, "passed": True, "summary_retained": True},
        )

    client = _client_with(
        runner=runner,
        audit_store=_StaticAuditStore(None),
    )

    response = client.post("/ask/stream", json={"question": "q", "config": "c0"})

    assert response.status_code == 200
    result_frames = []
    for block in response.text.split("\n\n"):
        if "event: result" in block:
            data_line = next(line for line in block.splitlines() if line.startswith("data: "))
            result_frames.append(json.loads(data_line.removeprefix("data: ")))
    assert len(result_frames) == 1
    payload = result_frames[0]
    assert payload["terminal_state"] == "done"
    assert payload["summary"] == "The query returned 1 row: `total` = 12.34."
    assert payload["provenance"]["config"] == "C0"
    assert payload["provenance"]["replay_endpoint"].endswith("/replay")
    assert payload["attempts"] == []
    assert payload["events"] == []
