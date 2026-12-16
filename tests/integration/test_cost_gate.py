"""Real PostgreSQL integration tests for the M6 cost gate.

These tests run against the seeded ``target_db`` (as ``ask_readonly``) and the
migrated ``app_db`` testcontainers using deterministic fake LLM clients.
"""

from __future__ import annotations

import time
from uuid import uuid4

import psycopg
import pytest
from integration_support import AppDb, SeededTargetDb
from themis_core.config import C3_CONFIG, PipelineConfig, SchemaMode
from themis_core.cost.explain import explain_validated_readonly
from themis_core.executor import execute_readonly
from themis_core.guardrails import validate_sql
from themis_core.index import build_index
from themis_core.orchestration.audit import PostgresAuditStore
from themis_core.orchestration.failures import FailureClass
from themis_core.orchestration.orchestrator import run_orchestrated
from themis_core.orchestration.state_machine import RunState
from themis_core.pipeline import PipelineStatus, run_pipeline
from themis_core.role_settings import StatementTimeout
from themis_core.schema import introspect_analytics
from themis_llm import LLMRequest, LLMResponse

pytestmark = pytest.mark.integration

TIMEOUT = StatementTimeout(raw="3s", seconds=3.0)
EXPENSIVE_SQL = "SELECT count(*) AS n FROM analytics.orders a CROSS JOIN analytics.orders b"
SELECTIVE_SQL = "SELECT count(*) AS product_count FROM analytics.products"


class _SequenceLLM:
    model = "test-model"
    base_url_host = "llm.example"

    def __init__(self, *responses: LLMResponse) -> None:
        self._responses = list(responses)
        self.requests: list[LLMRequest] = []

    def generate(self, request: LLMRequest) -> LLMResponse:
        self.requests.append(request)
        if not self._responses:
            raise AssertionError("unexpected LLM call")
        return self._responses.pop(0)


def _response(sql: str) -> LLMResponse:
    return LLMResponse(sql=sql, tables_used=["analytics.products"], assumptions=[])


def test_explain_is_read_only_non_analyze_and_does_not_execute_query(
    seeded_target_db: SeededTargetDb,
) -> None:
    snapshot = introspect_analytics(seeded_target_db.readonly_dsn)
    # This cross join would run effectively forever. With EXPLAIN (FORMAT JSON)
    # (and never ANALYZE) it returns a plan well below the tight timeout.
    validated = validate_sql(EXPENSIVE_SQL, snapshot, max_rows=50)

    started = time.monotonic()
    summary = explain_validated_readonly(
        seeded_target_db.readonly_dsn,
        validated,
        statement_timeout="3s",
    )
    elapsed = time.monotonic() - started

    assert elapsed < 10.0
    assert summary.root_node_type
    assert summary.plan_digest
    assert summary.root_total_cost > 1_000_000
    assert summary.max_plan_rows > 10_000

    # ask_readonly remains unable to write; explain did not alter any rows.
    with psycopg.connect(seeded_target_db.readonly_dsn, autocommit=True) as connection:
        before = connection.execute("SELECT count(*) FROM analytics.orders").fetchone()
        with pytest.raises(psycopg.errors.InsufficientPrivilege):
            connection.execute(
                "INSERT INTO warehouse.products (sku, product_name, category_id, "
                "list_price_cents, unit_cost_cents, launched_on) "
                "VALUES ('x', 'x', 1, 1, 1, DATE '2026-01-01')"
            )
        after = connection.execute("SELECT count(*) FROM analytics.orders").fetchone()
    assert before == after

    # The same query with the real executor hits the read-only statement timeout.
    with pytest.raises(Exception) as exc_info:
        execute_readonly(
            seeded_target_db.readonly_dsn,
            validated,
            max_rows=50,
            statement_timeout="1s",
        )
    assert getattr(exc_info.value, "timed_out", False) is True


def test_expensive_query_is_red_and_rejected_cost_when_repair_disabled(
    seeded_target_db: SeededTargetDb,
    app_db: AppDb,
) -> None:
    snapshot = introspect_analytics(seeded_target_db.readonly_dsn)
    store = PostgresAuditStore(app_db.dsn)
    request_id = str(uuid4())
    config = PipelineConfig(
        schema_mode=SchemaMode.FULL_DDL,
        repair=False,
        cost_gate=True,
    )
    llm = _SequenceLLM(_response(EXPENSIVE_SQL))

    result = run_orchestrated(
        "How many orders are there overall?",
        target_database_url=seeded_target_db.readonly_dsn,
        llm_client=llm,
        config=config,
        max_rows=50,
        statement_timeout=TIMEOUT,
        schema_snapshot=snapshot,
        audit_store=store,
        request_id=request_id,
    )

    assert result.status is PipelineStatus.REJECTED_COST
    assert result.terminal_state is RunState.REJECTED_COST
    assert result.error_code == "cost_red"
    assert result.error is not None
    assert "Hints:" in result.error
    assert "Add selective WHERE filters" in result.error
    assert result.explain_summary is not None
    assert result.explain_summary["root_total_cost"] > 1_000_000
    assert len(result.attempts) == 1
    assert result.attempts[0].failure_class is FailureClass.COST_RED
    assert result.attempts[0].explain_summary == result.explain_summary
    assert [event.to_state for event in result.events] == [
        RunState.RECEIVED,
        RunState.TRIAGE,
        RunState.CONTEXT_BUILD,
        RunState.GENERATE,
        RunState.VALIDATE,
        RunState.COST_CHECK,
        RunState.REJECTED_COST,
    ]
    assert len(llm.requests) == 1

    record = store.get(request_id)
    assert record is not None
    assert record.outcome is not None
    assert record.outcome.terminal_state is RunState.REJECTED_COST
    assert record.outcome.error_code == "cost_red"
    assert record.outcome.explain_summary == result.explain_summary
    assert len(record.attempts) == 1
    assert record.attempts[0].failure_class is FailureClass.COST_RED
    assert record.attempts[0].explain_summary == result.explain_summary

    with psycopg.connect(app_db.dsn, autocommit=True) as connection:
        assert connection.execute(
            "SELECT count(*) FROM public.schema_migrations WHERE version = '003_cost_summary'"
        ).fetchone() == (1,)
        attempt_type = connection.execute(
            "SELECT pg_typeof(explain_summary)::text FROM audit.attempts WHERE request_id = %s",
            (request_id,),
        ).fetchone()
        outcome_type = connection.execute(
            "SELECT pg_typeof(explain_summary)::text FROM audit.outcomes WHERE request_id = %s",
            (request_id,),
        ).fetchone()
    assert attempt_type == ("jsonb",)
    assert outcome_type == ("jsonb",)


def test_c3_repairs_cost_red_and_persists_explain_summaries(
    seeded_target_db: SeededTargetDb,
    app_db: AppDb,
) -> None:
    build_index(
        target_dsn=seeded_target_db.readonly_dsn,
        app_dsn=app_db.dsn,
    )
    snapshot = introspect_analytics(seeded_target_db.readonly_dsn)
    store = PostgresAuditStore(app_db.dsn)
    request_id = str(uuid4())
    llm = _SequenceLLM(_response(EXPENSIVE_SQL), _response(SELECTIVE_SQL))

    result = run_pipeline(
        "How many products are in the catalog?",
        target_database_url=seeded_target_db.readonly_dsn,
        llm_client=llm,
        config=C3_CONFIG,
        max_rows=50,
        statement_timeout=TIMEOUT,
        schema_snapshot=snapshot,
        app_database_url=app_db.dsn,
    )
    assert result.status is PipelineStatus.ANSWERED
    assert result.terminal_state is RunState.DONE
    assert result.row_count == 1
    assert [attempt.failure_class for attempt in result.attempts] == [
        FailureClass.COST_RED,
        None,
    ]
    assert all(attempt.explain_summary is not None for attempt in result.attempts)
    assert len(llm.requests) == 2

    # Attempt 1 repair prompt carries deterministic cost hints.
    repair_prompt = llm.requests[1].user_prompt
    assert "cost_red" in repair_prompt
    assert "Add selective WHERE filters" in repair_prompt
    assert "Attempt: 2 of 3" in repair_prompt

    # Same C3 flow through the orchestrator with audit persistence.
    audit_result = run_orchestrated(
        "How many products are in the catalog?",
        target_database_url=seeded_target_db.readonly_dsn,
        llm_client=_SequenceLLM(_response(EXPENSIVE_SQL), _response(SELECTIVE_SQL)),
        config=C3_CONFIG,
        max_rows=50,
        statement_timeout=TIMEOUT,
        schema_snapshot=snapshot,
        app_database_url=app_db.dsn,
        audit_store=store,
        request_id=request_id,
    )

    assert audit_result.status is PipelineStatus.ANSWERED
    assert audit_result.terminal_state is RunState.DONE
    assert [event.to_state for event in audit_result.events] == [
        RunState.RECEIVED,
        RunState.TRIAGE,
        RunState.CONTEXT_BUILD,
        RunState.GENERATE,
        RunState.VALIDATE,
        RunState.COST_CHECK,
        RunState.GENERATE,
        RunState.VALIDATE,
        RunState.COST_CHECK,
        RunState.EXECUTE,
        RunState.PRESENT,
        RunState.DONE,
    ]
    cost_events = [event for event in audit_result.events if event.to_state is RunState.COST_CHECK]
    assert [event.attempt_number for event in cost_events] == [1, 2]
    assert len(audit_result.attempts) == 2
    first_summary = audit_result.attempts[0].explain_summary
    second_summary = audit_result.attempts[1].explain_summary
    assert first_summary is not None
    assert second_summary is not None
    assert first_summary["root_total_cost"] > 1_000_000
    assert first_summary["plan_digest"] != second_summary["plan_digest"]
    assert audit_result.explain_summary == second_summary

    record = store.get(request_id)
    assert record is not None
    assert record.outcome is not None
    assert record.outcome.terminal_state is RunState.DONE
    assert record.outcome.explain_summary == second_summary
    assert len(record.attempts) == 2
    assert record.attempts[0].failure_class is FailureClass.COST_RED
    assert record.attempts[0].explain_summary == first_summary
    assert record.attempts[1].failure_class is None
    assert record.attempts[1].explain_summary == second_summary
