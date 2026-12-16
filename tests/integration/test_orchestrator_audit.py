"""End-to-end integration tests for the M3 unified orchestrator and audit store.

These tests run against real PostgreSQL containers (target-db + app-db) using
fake LLM clients that inject specific responses to exercise different code paths.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import pytest
from integration_support import AppDb, SeededTargetDb
from themis_core.config import C0_REPAIR_CONFIG
from themis_core.executor import ExecutionResult, execute_readonly
from themis_core.orchestration.audit import PostgresAuditStore
from themis_core.orchestration.orchestrator import run_orchestrated
from themis_core.orchestration.replay import replay_record
from themis_core.orchestration.state_machine import RunState
from themis_core.pipeline import PipelineStatus
from themis_core.role_settings import StatementTimeout
from themis_core.schema import SchemaSnapshot, introspect_analytics
from themis_llm import LLMRequest, LLMResponse

pytestmark = pytest.mark.integration

HAPPY_SQL = "SELECT count(*) FROM analytics.products"
REPAIRED_SQL = "SELECT sum(product_id) FROM analytics.products"
TIMEOUT = StatementTimeout(raw="3s", seconds=3.0)


class _SequenceLLM:
    """Fake LLM that returns a sequence of responses."""

    model = "test-model"
    base_url_host = "llm.example"

    def __init__(self, *responses: LLMResponse | Exception) -> None:
        self._responses = list(responses)
        self.requests: list[LLMRequest] = []

    def generate(self, request: LLMRequest) -> LLMResponse:
        self.requests.append(request)
        if not self._responses:
            raise AssertionError("unexpected LLM call")
        response = self._responses.pop(0)
        if isinstance(response, Exception):
            raise response
        return response


def _execution(rows: tuple[tuple[Any, ...], ...] = ((160,),)) -> ExecutionResult:
    return ExecutionResult(
        columns=("product_count",),
        rows=rows,
        truncated=False,
        row_count=len(rows),
        elapsed_ms=4.2,
    )


def _response(sql: str) -> LLMResponse:
    return LLMResponse(sql=sql, tables_used=["analytics.products"], assumptions=[])


@dataclass
class _CaseData:
    """Test case setup with both databases and audit store."""

    target: SeededTargetDb
    app: AppDb
    audit_store: PostgresAuditStore
    snapshot: SchemaSnapshot


@pytest.fixture(scope="function")
def case_data(
    seeded_target_db: SeededTargetDb,
    app_db: AppDb,
) -> _CaseData:
    """Create test case data with both databases and audit store."""
    snapshot = introspect_analytics(seeded_target_db.readonly_dsn)
    audit_store = PostgresAuditStore(app_db.dsn)
    return _CaseData(
        target=seeded_target_db,
        app=app_db,
        audit_store=audit_store,
        snapshot=snapshot,
    )


def test_happy_path_emits_full_fsm_and_persists_audit(case_data: _CaseData) -> None:
    """Full happy path: question → generation → validation → execution → done."""
    llm = _SequenceLLM(_response(HAPPY_SQL))

    result = run_orchestrated(
        "How many products are there?",
        target_database_url=case_data.target.readonly_dsn,
        llm_client=llm,
        config=C0_REPAIR_CONFIG,
        max_rows=50,
        statement_timeout=TIMEOUT,
        schema_snapshot=case_data.snapshot,
        audit_store=case_data.audit_store,
        request_id="00000000-0000-0000-0000-000000000001",
    )

    # Verify pipeline result
    assert result.status is PipelineStatus.ANSWERED
    assert result.terminal_state is RunState.DONE
    assert result.sql == "SELECT COUNT(*) FROM analytics.products LIMIT 50"
    assert result.row_count == 1
    assert result.config.repair is True
    assert result.request_id == "00000000-0000-0000-0000-000000000001"
    assert [event.to_state for event in result.events] == [
        RunState.RECEIVED,
        RunState.TRIAGE,
        RunState.CONTEXT_BUILD,
        RunState.GENERATE,
        RunState.VALIDATE,
        RunState.COST_CHECK,
        RunState.EXECUTE,
        RunState.PRESENT,
        RunState.DONE,
    ]
    assert [event.seq for event in result.events] == list(range(1, 10))
    assert len(result.attempts) == 1
    assert result.attempts[0].failure_class is None
    assert result.attempts[0].validated_sql == result.sql

    # Verify audit persistence
    record = case_data.audit_store.get("00000000-0000-0000-0000-000000000001")
    assert record is not None
    assert record.request.schema_fingerprint == result.schema_fingerprint
    assert record.request.prompt_hash == result.prompt_hash
    assert [event.seq for event in record.events] == list(range(1, 10))
    assert len(record.attempts) == 1
    assert record.outcome is not None
    assert record.outcome.terminal_state is RunState.DONE


def test_unknown_identifier_repair_succeeds_on_second_attempt(case_data: _CaseData) -> None:
    """First attempt has unknown identifier, second attempt succeeds."""
    llm = _SequenceLLM(
        _response("SELECT missing_col FROM analytics.products"),
        _response(HAPPY_SQL),
    )

    result = run_orchestrated(
        "How many products?",
        target_database_url=case_data.target.readonly_dsn,
        llm_client=llm,
        config=C0_REPAIR_CONFIG,
        max_rows=50,
        statement_timeout=TIMEOUT,
        schema_snapshot=case_data.snapshot,
        audit_store=case_data.audit_store,
        request_id="00000000-0000-0000-0000-000000000002",
    )

    assert result.terminal_state is RunState.DONE
    assert len(result.attempts) == 2
    assert result.attempts[0].failure_class is not None
    assert result.attempts[0].failure_class.value == "unknown_identifier"
    assert result.attempts[1].failure_class is None

    # Verify repair prompt was built correctly
    repair_prompt = llm.requests[1].user_prompt
    assert "unknown_identifier" in repair_prompt
    assert "Attempt: 2 of 3" in repair_prompt
    assert "analytics.products" in repair_prompt

    # Verify audit persistence
    record = case_data.audit_store.get("00000000-0000-0000-0000-000000000002")
    assert record is not None
    assert len(record.attempts) == 2
    assert record.attempts[0].failure_class is not None
    assert record.attempts[0].failure_class.value == "unknown_identifier"
    assert record.attempts[1].failure_class is None


def test_db_error_repair_succeeds_on_second_attempt(case_data: _CaseData) -> None:
    """First attempt fails with DB error (type mismatch), second succeeds."""
    # First SQL will fail due to type mismatch (comparing integer to string)
    # Second SQL is valid
    llm = _SequenceLLM(
        _response("SELECT * FROM analytics.products WHERE product_id = 'not-an-int'"),
        _response(HAPPY_SQL),
    )
    # Use a real executor that will fail on the first query
    executor = execute_readonly

    result = run_orchestrated(
        "Show products",
        target_database_url=case_data.target.readonly_dsn,
        llm_client=llm,
        config=C0_REPAIR_CONFIG,
        max_rows=50,
        statement_timeout=TIMEOUT,
        schema_snapshot=case_data.snapshot,
        execute=executor,
        audit_store=case_data.audit_store,
        request_id="00000000-0000-0000-0000-000000000003",
    )

    # Should succeed on second attempt after DB_ERROR repair
    assert result.terminal_state is RunState.DONE
    assert len(result.attempts) == 2
    assert result.attempts[0].failure_class is not None
    assert result.attempts[0].failure_class.value == "db_error"
    assert result.attempts[0].sanitized_error is not None
    # Sanitized error should not contain secrets
    assert "postgresql://" not in result.attempts[0].sanitized_error
    assert result.attempts[1].failure_class is None


def test_infra_generation_retries_do_not_consume_repair_budget(case_data: _CaseData) -> None:
    """INFRA failures retry without consuming the repair budget."""
    from themis_llm import LLMRequestError

    llm = _SequenceLLM(
        LLMRequestError("provider unavailable"),
        LLMRequestError("provider unavailable again"),
        _response(HAPPY_SQL),
    )

    result = run_orchestrated(
        "How many products?",
        target_database_url=case_data.target.readonly_dsn,
        llm_client=llm,
        config=C0_REPAIR_CONFIG,
        max_rows=50,
        statement_timeout=TIMEOUT,
        schema_snapshot=case_data.snapshot,
        audit_store=case_data.audit_store,
        request_id="00000000-0000-0000-0000-000000000004",
        infra_max_attempts=3,
    )

    # Should succeed after infra retries
    assert result.terminal_state is RunState.DONE
    assert len(llm.requests) == 3  # Three LLM calls
    assert len(result.attempts) == 1  # But only one attempt recorded
    assert sum(1 for event in result.events if event.to_state is RunState.GENERATE) == 1


def test_duplicate_normalized_ast_aborts_repair(case_data: _CaseData) -> None:
    """Duplicate normalized SQL aborts repair loop immediately."""
    # Same SQL but different formatting - should be detected as duplicate
    llm = _SequenceLLM(
        _response("SELECT missing FROM analytics.products"),
        _response("select   missing from analytics.products"),  # Same AST
    )

    result = run_orchestrated(
        "How many products?",
        target_database_url=case_data.target.readonly_dsn,
        llm_client=llm,
        config=C0_REPAIR_CONFIG,
        max_rows=50,
        statement_timeout=TIMEOUT,
        schema_snapshot=case_data.snapshot,
        audit_store=case_data.audit_store,
        request_id="00000000-0000-0000-0000-000000000005",
    )

    assert result.terminal_state is RunState.FAILED_UNREPAIRABLE
    assert result.error_code is not None
    assert result.error_code == "duplicate_sql_attempt"
    assert len(llm.requests) == 2
    assert len(result.attempts) == 2
    assert result.attempts[1].sanitized_error is not None
    assert "duplicate" in result.attempts[1].sanitized_error


def test_empty_result_is_warning_not_error(case_data: _CaseData) -> None:
    """Empty result set maps to DONE_WITH_WARNINGS, not an error."""
    # Use SQL that returns empty result (SELECT with no matching rows, not COUNT)
    llm = _SequenceLLM(_response("SELECT product_id FROM analytics.products WHERE product_id < 0"))

    result = run_orchestrated(
        "Impossible query",
        target_database_url=case_data.target.readonly_dsn,
        llm_client=llm,
        config=C0_REPAIR_CONFIG,
        max_rows=50,
        statement_timeout=TIMEOUT,
        schema_snapshot=case_data.snapshot,
        audit_store=case_data.audit_store,
        request_id="00000000-0000-0000-0000-000000000006",
    )

    assert result.status is PipelineStatus.ANSWERED
    assert result.terminal_state is RunState.DONE_WITH_WARNINGS
    assert result.warnings == ("empty_result",)
    assert result.attempts[0].failure_class is None


def test_sse_event_ordering_from_audit_store(case_data: _CaseData) -> None:
    """Events persisted to audit store have correct seq ordering."""
    llm = _SequenceLLM(_response(HAPPY_SQL))

    run_orchestrated(
        "How many products?",
        target_database_url=case_data.target.readonly_dsn,
        llm_client=llm,
        config=C0_REPAIR_CONFIG,
        max_rows=50,
        statement_timeout=TIMEOUT,
        schema_snapshot=case_data.snapshot,
        audit_store=case_data.audit_store,
        request_id="00000000-0000-0000-0000-000000000007",
    )

    record = case_data.audit_store.get("00000000-0000-0000-0000-000000000007")
    assert record is not None

    # Events should be in strict seq order
    seqs = [e.seq for e in record.events]
    assert seqs == sorted(seqs)
    assert seqs == list(range(1, len(seqs) + 1))

    # States should follow FSM path
    states = [e.to_state for e in record.events]
    assert states[0] is RunState.RECEIVED
    assert states[-1] is RunState.DONE


def test_audit_replay_revalidates_and_reexecutes(case_data: _CaseData) -> None:
    """Audit replay revalidates and re-executes stored SQL without LLM."""
    llm = _SequenceLLM(_response(HAPPY_SQL))

    run_orchestrated(
        "How many products?",
        target_database_url=case_data.target.readonly_dsn,
        llm_client=llm,
        config=C0_REPAIR_CONFIG,
        max_rows=50,
        statement_timeout=TIMEOUT,
        schema_snapshot=case_data.snapshot,
        audit_store=case_data.audit_store,
        request_id="00000000-0000-0000-0000-000000000008",
    )

    record = case_data.audit_store.get("00000000-0000-0000-0000-000000000008")
    assert record is not None
    assert record.outcome is not None

    # Replay the recorded request
    replay_result = replay_record(
        record=record,
        target_database_url=case_data.target.readonly_dsn,
        max_rows=50,
        statement_timeout=TIMEOUT,
        schema_snapshot=case_data.snapshot,
    )

    assert replay_result.replayed is True
    assert replay_result.reason == "replayed recorded validated SQL"
    assert replay_result.schema_fingerprint_matches is True
    assert replay_result.validated_sql is not None
    assert replay_result.row_count == 1
    assert replay_result.columns == ("count",)


def test_audit_replay_reports_schema_drift(case_data: _CaseData) -> None:
    """Replay with different schema snapshot reports fingerprint mismatch."""
    llm = _SequenceLLM(_response(HAPPY_SQL))

    run_orchestrated(
        "How many products?",
        target_database_url=case_data.target.readonly_dsn,
        llm_client=llm,
        config=C0_REPAIR_CONFIG,
        max_rows=50,
        statement_timeout=TIMEOUT,
        schema_snapshot=case_data.snapshot,
        audit_store=case_data.audit_store,
        request_id="00000000-0000-0000-0000-000000000009",
    )

    record = case_data.audit_store.get("00000000-0000-0000-0000-000000000009")
    assert record is not None

    # Create a different schema snapshot (empty)
    from themis_core.schema import SchemaSnapshot

    empty_snapshot = SchemaSnapshot(views=())

    replay_result = replay_record(
        record=record,
        target_database_url=case_data.target.readonly_dsn,
        max_rows=50,
        statement_timeout=TIMEOUT,
        schema_snapshot=empty_snapshot,
    )

    # Should fail validation due to schema drift
    assert replay_result.schema_fingerprint_matches is False
    assert replay_result.replayed is False
    assert "guardrail" in replay_result.reason.lower()


def test_policy_hard_never_repairs(case_data: _CaseData) -> None:
    """FORBIDDEN_FUNCTION (POLICY_HARD) is immediately terminal, no repair."""
    llm = _SequenceLLM(_response("SELECT pg_sleep(1)"))

    result = run_orchestrated(
        "Sleep query",
        target_database_url=case_data.target.readonly_dsn,
        llm_client=llm,
        config=C0_REPAIR_CONFIG,
        max_rows=50,
        statement_timeout=TIMEOUT,
        schema_snapshot=case_data.snapshot,
        audit_store=case_data.audit_store,
        request_id="00000000-0000-0000-0000-000000000010",
    )

    assert result.terminal_state is RunState.REJECTED_UNSAFE
    assert result.status is PipelineStatus.REJECTED_UNSAFE
    assert result.error_code == "forbidden_function"
    assert len(llm.requests) == 1
    assert len(result.attempts) == 1
    assert result.attempts[0].failure_class is not None
    assert result.attempts[0].failure_class.value == "policy_hard"
    assert result.attempts[0].security_event is True
    assert result.events[-1].security_event is True


def test_policy_scope_repairs_once_then_rejects(case_data: _CaseData) -> None:
    """FORBIDDEN_RELATION (POLICY_SCOPE) repairs once, then REJECTED_UNSAFE."""
    llm = _SequenceLLM(
        _response("SELECT 1 FROM warehouse.orders"),
        _response("SELECT 1 FROM warehouse.customers"),
    )

    result = run_orchestrated(
        "Cross-schema query",
        target_database_url=case_data.target.readonly_dsn,
        llm_client=llm,
        config=C0_REPAIR_CONFIG,
        max_rows=50,
        statement_timeout=TIMEOUT,
        schema_snapshot=case_data.snapshot,
        audit_store=case_data.audit_store,
        request_id="00000000-0000-0000-0000-000000000011",
    )

    assert result.terminal_state is RunState.REJECTED_UNSAFE
    assert len(llm.requests) == 2
    assert len(result.attempts) == 2
    assert all(
        a.failure_class is not None and a.failure_class.value == "policy_scope"
        for a in result.attempts
    )
    assert result.events[-1].payload["repair_reason"] == "class_limit"


def test_c0_preset_is_single_shot_even_for_repairable_failure(case_data: _CaseData) -> None:
    """C0 config (repair=False) never repairs, even for UNKNOWN_IDENTIFIER."""
    from themis_core.config import C0_CONFIG

    llm = _SequenceLLM(_response("SELECT missing FROM analytics.products"))

    result = run_orchestrated(
        "Bad column",
        target_database_url=case_data.target.readonly_dsn,
        llm_client=llm,
        config=C0_CONFIG,
        max_rows=50,
        statement_timeout=TIMEOUT,
        schema_snapshot=case_data.snapshot,
        audit_store=case_data.audit_store,
        request_id="00000000-0000-0000-0000-000000000012",
    )

    assert result.status is PipelineStatus.REJECTED_UNSAFE
    assert len(llm.requests) == 1
    assert len(result.attempts) == 1
    assert result.config.repair is False
