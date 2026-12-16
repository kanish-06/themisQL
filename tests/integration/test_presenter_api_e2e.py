"""End-to-end API + grounded presenter integration tests on real PostgreSQL.

These tests exercise the real FastAPI routes, unified orchestrator, guardrail
engine, read-only executor, grounded presenter and append-only audit store. The
only substituted component is the LLM client: it returns deterministic SQL so no
external provider is contacted and replay can assert that the LLM is never
called again.
"""

from __future__ import annotations

import json
from typing import Any

import psycopg
import pytest
from fastapi.testclient import TestClient
from integration_support import AppDb, SeededTargetDb
from themis_api.ask import get_llm_client
from themis_api.audit_api import get_audit_store
from themis_api.config import Settings, get_settings
from themis_api.main import create_app, get_audit_store_dependency
from themis_core.index import build_index
from themis_core.orchestration.audit import PostgresAuditStore
from themis_llm import LLMRequest, LLMResponse

pytestmark = pytest.mark.integration

NET_REVENUE_SQL = """
SELECT SUM(oi.gross_amount_cents - oi.discount_cents) / 100.0 AS net_revenue
FROM analytics.order_items AS oi
JOIN analytics.orders AS o ON o.order_id = oi.order_id
WHERE o.stat_cd IN ('C', 'S') AND o.is_test = false
"""
PRODUCT_COUNT_SQL = "SELECT count(*) AS product_count FROM analytics.products"


class _QueueLLM:
    """Deterministic fake LLM that fails loudly if called more times than expected."""

    model = "test-model"
    base_url_host = "llm.example"

    def __init__(self, *responses: LLMResponse) -> None:
        self._responses = list(responses)
        self.calls = 0

    def generate(self, request: LLMRequest) -> LLMResponse:
        self.calls += 1
        if not self._responses:
            raise AssertionError("unexpected LLM call (replay must never call the LLM)")
        return self._responses.pop(0)


def _response(sql: str, tables: list[str]) -> LLMResponse:
    return LLMResponse(sql=sql, tables_used=tables, assumptions=[])


def _api_client(
    target: SeededTargetDb,
    app: AppDb,
    llm: _QueueLLM,
) -> tuple[TestClient, PostgresAuditStore]:
    store = PostgresAuditStore(app.dsn)
    application = create_app()
    settings = Settings.model_validate(
        {
            "TARGET_DATABASE_URL": target.readonly_dsn,
            "APP_DATABASE_URL": app.dsn,
            "ASK_MAX_ROWS": 50,
            "ASK_REPAIR_ENABLED": False,
        }
    )
    application.dependency_overrides[get_settings] = lambda: settings
    application.dependency_overrides[get_llm_client] = lambda: llm
    application.dependency_overrides[get_audit_store_dependency] = lambda: store
    application.dependency_overrides[get_audit_store] = lambda: store
    return TestClient(application), store


def _parse_sse(text: str) -> list[tuple[str, dict[str, Any]]]:
    frames: list[tuple[str, dict[str, Any]]] = []
    for block in text.split("\n\n"):
        event = "message"
        data_lines: list[str] = []
        for raw_line in block.splitlines():
            line = raw_line.rstrip("\r")
            if line.startswith("event:"):
                event = line.removeprefix("event:").strip()
            elif line.startswith("data:"):
                value = line.removeprefix("data:")
                data_lines.append(value[1:] if value.startswith(" ") else value)
        if data_lines:
            frames.append((event, json.loads("\n".join(data_lines))))
    return frames


def test_ask_get_persists_grounded_payload_and_replay_skips_llm(
    seeded_target_db: SeededTargetDb,
    app_db: AppDb,
) -> None:
    build_index(target_dsn=seeded_target_db.readonly_dsn, app_dsn=app_db.dsn)
    llm = _QueueLLM(
        _response(NET_REVENUE_SQL, ["analytics.order_items", "analytics.orders"]),
    )
    client, store = _api_client(seeded_target_db, app_db, llm)

    ask_response = client.post(
        "/ask",
        json={"question": "What was net revenue?", "config": "c2"},
    )

    assert ask_response.status_code == 200
    body = ask_response.json()
    assert body["status"] == "answered"
    assert body["terminal_state"] == "done"
    assert body["row_count"] == 1
    assert len(body["rows"]) == 1
    assert body["summary"] is not None
    assert "net_revenue" in body["summary"]
    assert body["grounding"]["passed"] is True
    assert body["grounding"]["summary_retained"] is True
    assert body["grounding"]["numbers_checked"] >= 1
    assert body["provenance"]["config"] == "C2"
    assert body["provenance"]["metric_bindings"]["metrics"][0]["id"] == "net_revenue"
    assert body["provenance"]["validated_sql"] is not None
    assert "LIMIT" in body["provenance"]["validated_sql"]
    assert body["provenance"]["audit_id"] == body["request_id"]
    assert body["provenance"]["replay_endpoint"] == f"/ask/{body['request_id']}/replay"
    assert len(body["attempts"]) == 1
    assert llm.calls == 1

    request_id = body["request_id"]
    assert isinstance(request_id, str) and request_id

    # The append-only outcome row stores the full typed answer snapshot as JSONB.
    record = store.get(request_id)
    assert record is not None
    assert record.outcome is not None
    assert isinstance(record.outcome.answer_payload, dict)
    assert record.outcome.answer_payload["summary"] == body["summary"]
    assert record.outcome.answer_payload["config_label"] == "C2"
    assert record.outcome.answer_payload["metric_bindings"]["metrics"][0]["id"] == "net_revenue"
    assert record.outcome.answer_payload["rows"] == body["rows"]

    with psycopg.connect(app_db.dsn, autocommit=True) as connection:
        assert connection.execute(
            "SELECT count(*) FROM public.schema_migrations WHERE version = '004_answer_payload'"
        ).fetchone() == (1,)
        assert connection.execute(
            "SELECT pg_typeof(answer_payload)::text FROM audit.outcomes WHERE request_id = %s",
            (request_id,),
        ).fetchone() == ("jsonb",)
        assert connection.execute(
            """
            SELECT answer_payload->>'terminal_state', answer_payload->>'summary'
            FROM audit.outcomes WHERE request_id = %s
            """,
            (request_id,),
        ).fetchone() == ("done", body["summary"])

    # GET /ask/{id} reconstructs the same typed contract from the persisted snapshot.
    persisted_response = client.get(f"/ask/{request_id}")
    assert persisted_response.status_code == 200
    persisted = persisted_response.json()
    for field in (
        "status",
        "terminal_state",
        "question",
        "sql",
        "columns",
        "rows",
        "row_count",
        "truncated",
        "summary",
        "grounding",
        "warnings",
        "request_id",
    ):
        assert persisted[field] == body[field], field
    assert persisted["provenance"]["config"] == "C2"
    assert persisted["provenance"]["validated_sql"] == body["provenance"]["validated_sql"]
    assert persisted["provenance"]["metric_bindings"]["metrics"][0]["id"] == "net_revenue"
    assert persisted["provenance"]["explain_summary"] == body["provenance"]["explain_summary"]
    assert len(persisted["attempts"]) == 1
    assert persisted["attempts"][0]["validated_sql"] == body["attempts"][0]["validated_sql"]

    # One-click replay revalidates/re-executes the stored SQL and re-grounds without the LLM.
    calls_before_replay = llm.calls
    replay_response = client.post(f"/ask/{request_id}/replay")
    assert replay_response.status_code == 200
    replay = replay_response.json()
    assert replay["replayed"] is True
    assert replay["request_id"] == request_id
    assert replay["audit_id"] == request_id
    assert replay["row_count"] == body["row_count"]
    assert replay["rows"] == body["rows"]
    assert replay["columns"] == body["columns"]
    assert replay["truncated"] is False
    assert replay["schema_fingerprint_matches"] is True
    assert replay["validated_sql"] is not None
    assert replay["summary"] == body["summary"]
    assert replay["grounding"]["passed"] is True
    assert llm.calls == calls_before_replay


def test_ask_stream_sse_emits_transitions_typed_result_and_persisted_get(
    seeded_target_db: SeededTargetDb,
    app_db: AppDb,
) -> None:
    build_index(target_dsn=seeded_target_db.readonly_dsn, app_dsn=app_db.dsn)
    llm = _QueueLLM(_response(PRODUCT_COUNT_SQL, ["analytics.products"]))
    client, store = _api_client(seeded_target_db, app_db, llm)

    stream_response = client.post(
        "/ask/stream",
        json={"question": "How many products are in the catalog?", "config": "c2"},
    )

    assert stream_response.status_code == 200
    assert stream_response.headers["content-type"].startswith("text/event-stream")
    frames = _parse_sse(stream_response.text)
    transitions = [payload for event, payload in frames if event == "transition"]
    results = [payload for event, payload in frames if event == "result"]
    assert transitions
    assert len(results) == 1

    states = [event["to_state"] for event in transitions]
    assert states[:8] == [
        "received",
        "triage",
        "context_build",
        "generate",
        "validate",
        "cost_check",
        "execute",
        "present",
    ]
    assert states[-1] == "done"

    result = results[0]
    assert result["status"] == "answered"
    assert result["terminal_state"] == "done"
    assert result["row_count"] == 1
    assert result["rows"] == [[160]]
    assert result["summary"] is not None
    assert "product_count" in result["summary"]
    assert result["grounding"]["passed"] is True
    assert result["provenance"]["config"] == "C2"
    assert result["provenance"]["validated_sql"] is not None
    assert "LIMIT" in result["provenance"]["validated_sql"]
    assert result["provenance"]["metric_bindings"] is not None
    assert result["request_id"] is not None
    assert result["provenance"]["replay_endpoint"] == f"/ask/{result['request_id']}/replay"
    assert len(result["attempts"]) == 1
    assert len(result["events"]) == len(transitions)
    assert llm.calls == 1

    # The same SSE run is persisted as one answer payload and readable through GET /ask/{id}.
    request_id = result["request_id"]
    record = store.get(request_id)
    assert record is not None
    assert record.outcome is not None
    assert record.outcome.answer_payload is not None
    assert record.outcome.answer_payload["summary"] == result["summary"]
    assert record.outcome.answer_payload["config_label"] == "C2"

    persisted_response = client.get(f"/ask/{request_id}")
    assert persisted_response.status_code == 200
    persisted = persisted_response.json()
    assert persisted["summary"] == result["summary"]
    assert persisted["rows"] == result["rows"]
    assert persisted["grounding"]["passed"] is True
    assert persisted["provenance"]["config"] == "C2"
    assert persisted["provenance"]["validated_sql"] == result["provenance"]["validated_sql"]
    assert persisted["attempts"][0]["validated_sql"] == result["attempts"][0]["validated_sql"]

    # Replay after the SSE run also avoids the LLM.
    calls_before_replay = llm.calls
    replay = client.post(f"/ask/{request_id}/replay")
    assert replay.status_code == 200
    replay_body = replay.json()
    assert replay_body["replayed"] is True
    assert replay_body["rows"] == [[160]]
    assert replay_body["summary"] == result["summary"]
    assert replay_body["grounding"]["passed"] is True
    assert llm.calls == calls_before_replay
