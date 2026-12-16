"""Unit tests for the unified M3 orchestrator and bounded repair loop."""

from __future__ import annotations

import itertools
from dataclasses import dataclass
from typing import Any

import pytest
from themis_core.config import C0_CONFIG, C0_REPAIR_CONFIG
from themis_core.executor import ExecutionError, ExecutionResult
from themis_core.guardrails import ValidatedSQL
from themis_core.orchestration.attempts import AttemptRecord
from themis_core.orchestration.audit import (
    AuditOutcomeRecord,
    AuditRecord,
    AuditRequestRecord,
)
from themis_core.orchestration.events import TransitionEvent
from themis_core.orchestration.failures import FailureClass
from themis_core.orchestration.orchestrator import run_orchestrated
from themis_core.orchestration.stages import TriageDecision, TriageKind
from themis_core.orchestration.state_machine import RunState
from themis_core.pipeline import PipelineStatus
from themis_core.role_settings import StatementTimeout
from themis_core.schema import (
    SchemaColumn,
    SchemaSnapshot,
    SchemaView,
)
from themis_llm import LLMRequest, LLMRequestError, LLMResponse

TIMEOUT = StatementTimeout(raw="3s", seconds=3.0)
DSN = "postgresql://test/db"
HAPPY_SQL = "SELECT count(*) FROM analytics.products"
REPAIRED_SQL = "SELECT sum(product_id) FROM analytics.products"


class _SequenceLLM:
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


@dataclass
class _SequenceExecutor:
    outcomes: list[ExecutionResult | Exception]
    calls: list[ValidatedSQL]

    def __init__(self, *outcomes: ExecutionResult | Exception) -> None:
        self.outcomes = list(outcomes)
        self.calls = []

    def __call__(
        self,
        dsn: str,
        sql: ValidatedSQL,
        *,
        max_rows: int,
        statement_timeout: StatementTimeout,
    ) -> ExecutionResult:
        assert dsn == DSN
        assert max_rows == 50
        assert statement_timeout == TIMEOUT
        self.calls.append(sql)
        if not self.outcomes:
            raise AssertionError("unexpected executor call")
        outcome = self.outcomes.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome


class _RecordingAuditStore:
    def __init__(self) -> None:
        self.requests: list[AuditRequestRecord] = []
        self.events: list[TransitionEvent] = []
        self.attempts: list[AttemptRecord] = []
        self.outcomes: list[AuditOutcomeRecord] = []

    def start_request(self, record: AuditRequestRecord) -> None:
        self.requests.append(record)

    def record_event(self, event: TransitionEvent) -> None:
        self.events.append(event)

    def record_attempt(self, attempt: AttemptRecord) -> None:
        self.attempts.append(attempt)

    def finish_request(self, outcome: AuditOutcomeRecord) -> None:
        self.outcomes.append(outcome)

    def get(self, request_id: str) -> AuditRecord | None:
        return None

    def list_events(self, request_id: str) -> tuple[TransitionEvent, ...]:
        return tuple(event for event in self.events if event.request_id == request_id)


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


def _run(
    llm: _SequenceLLM,
    executor: _SequenceExecutor,
    *,
    config: Any = C0_REPAIR_CONFIG,
    store: _RecordingAuditStore | None = None,
    **kwargs: Any,
) -> Any:
    return run_orchestrated(
        "How many products are there?",
        target_database_url=DSN,
        llm_client=llm,
        config=config,
        max_rows=50,
        statement_timeout=TIMEOUT,
        schema_snapshot=_snapshot(),
        execute=executor,
        audit_store=store,
        request_id="00000000-0000-0000-0000-000000000001",
        sleep=lambda _: None,
        **kwargs,
    )


def test_happy_path_emits_full_fsm_and_persists_audit() -> None:
    store = _RecordingAuditStore()
    llm = _SequenceLLM(_response(HAPPY_SQL))
    executor = _SequenceExecutor(_execution())

    result = _run(llm, executor, store=store)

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
    assert len(store.requests) == 1
    assert store.requests[0].schema_fingerprint == result.schema_fingerprint
    assert store.requests[0].prompt_hash == result.prompt_hash
    assert [event.seq for event in store.events] == list(range(1, 10))
    assert len(store.attempts) == 1
    assert store.outcomes[0].terminal_state is RunState.DONE


def test_three_generation_attempt_cap_is_shared() -> None:
    store = _RecordingAuditStore()
    llm = _SequenceLLM(
        _response("SELECT missing_one FROM analytics.products"),
        _response("SELECT missing_two FROM analytics.products"),
        _response("SELECT missing_three FROM analytics.products"),
    )
    executor = _SequenceExecutor()

    result = _run(llm, executor, store=store)

    assert result.terminal_state is RunState.FAILED_UNREPAIRABLE
    assert len(llm.requests) == 3
    assert len(result.attempts) == 3
    assert [attempt.attempt_number for attempt in result.attempts] == [1, 2, 3]
    assert all(
        attempt.failure_class is FailureClass.UNKNOWN_IDENTIFIER for attempt in result.attempts
    )
    assert len(executor.calls) == 0
    assert sum(1 for event in result.events if event.to_state is RunState.GENERATE) == 3
    assert result.events[-1].payload["repair_reason"] == "budget_exhausted"
    assert len(store.attempts) == 3
    assert store.outcomes[0].terminal_state is RunState.FAILED_UNREPAIRABLE


def test_wall_clock_cap_blocks_repair() -> None:
    clock = itertools.chain([0.0], itertools.repeat(61.0))
    llm = _SequenceLLM(_response("SELECT missing FROM analytics.products"))
    executor = _SequenceExecutor()

    result = _run(
        llm,
        executor,
        wall_clock_seconds=60.0,
        repair_clock=lambda: next(clock),
    )

    assert result.terminal_state is RunState.FAILED_UNREPAIRABLE
    assert len(llm.requests) == 1
    assert result.events[-1].payload["repair_reason"] == "wall_clock_exceeded"


def test_policy_hard_rejects_immediately_and_never_repairs() -> None:
    store = _RecordingAuditStore()
    llm = _SequenceLLM(_response("DELETE FROM analytics.products"))
    executor = _SequenceExecutor()

    result = _run(llm, executor, store=store)

    assert result.terminal_state is RunState.REJECTED_UNSAFE
    assert result.status is PipelineStatus.REJECTED_UNSAFE
    assert result.error_code == "forbidden_statement"
    assert len(llm.requests) == 1
    assert len(result.attempts) == 1
    assert result.attempts[0].failure_class is FailureClass.POLICY_HARD
    assert result.attempts[0].security_event is True
    assert result.events[-1].security_event is True
    assert store.outcomes[0].security_event is True
    assert executor.calls == []


def test_policy_scope_repairs_at_most_once() -> None:
    llm = _SequenceLLM(
        _response("SELECT 1 FROM warehouse.orders"),
        _response("SELECT 1 FROM warehouse.customers"),
    )
    executor = _SequenceExecutor()

    result = _run(llm, executor)

    assert result.terminal_state is RunState.REJECTED_UNSAFE
    assert len(llm.requests) == 2
    assert len(result.attempts) == 2
    assert all(attempt.failure_class is FailureClass.POLICY_SCOPE for attempt in result.attempts)
    assert result.events[-1].payload["repair_reason"] == "class_limit"


def test_timeout_repairs_at_most_once() -> None:
    llm = _SequenceLLM(_response(HAPPY_SQL), _response(REPAIRED_SQL))
    executor = _SequenceExecutor(
        ExecutionError("canceling statement due to statement timeout", timed_out=True),
        ExecutionError("canceling statement due to statement timeout", timed_out=True),
    )

    result = _run(llm, executor)

    assert result.terminal_state is RunState.FAILED_UNREPAIRABLE
    assert len(llm.requests) == 2
    assert len(result.attempts) == 2
    assert all(attempt.failure_class is FailureClass.TIMEOUT for attempt in result.attempts)
    assert result.events[-1].payload["repair_reason"] == "class_limit"


def test_duplicate_normalized_ast_aborts_repair() -> None:
    llm = _SequenceLLM(
        _response("SELECT missing FROM analytics.products"),
        _response("select   missing from analytics.products"),
    )
    executor = _SequenceExecutor()

    result = _run(llm, executor)

    assert result.terminal_state is RunState.FAILED_UNREPAIRABLE
    assert result.error_code == "duplicate_sql_attempt"
    assert len(llm.requests) == 2
    assert len(result.attempts) == 2
    assert result.attempts[1].sanitized_error is not None
    assert "duplicate" in result.attempts[1].sanitized_error


def test_empty_result_is_a_warning_not_an_error() -> None:
    llm = _SequenceLLM(_response(HAPPY_SQL))
    executor = _SequenceExecutor(_execution(rows=()))

    result = _run(llm, executor)

    assert result.status is PipelineStatus.ANSWERED
    assert result.terminal_state is RunState.DONE_WITH_WARNINGS
    assert result.warnings == ("empty_result",)
    assert result.attempts[0].failure_class is None


def test_infra_generation_retries_do_not_consume_repair_budget() -> None:
    llm = _SequenceLLM(
        LLMRequestError("provider unavailable"),
        LLMRequestError("provider unavailable again"),
        _response(HAPPY_SQL),
    )
    executor = _SequenceExecutor(_execution())

    result = _run(llm, executor, infra_max_attempts=3)

    assert result.terminal_state is RunState.DONE
    assert len(llm.requests) == 3
    assert len(result.attempts) == 1
    assert sum(1 for event in result.events if event.to_state is RunState.GENERATE) == 1


def test_infra_generation_exhaustion_is_terminal_without_repair() -> None:
    llm = _SequenceLLM(
        LLMRequestError("provider unavailable"),
        LLMRequestError("provider unavailable"),
        LLMRequestError("provider unavailable"),
    )
    executor = _SequenceExecutor()

    result = _run(llm, executor, infra_max_attempts=3)

    assert result.terminal_state is RunState.FAILED_UNREPAIRABLE
    assert result.status is PipelineStatus.FAILED
    assert result.error_code == "llm_http_error"
    assert len(result.attempts) == 1
    assert result.attempts[0].failure_class is FailureClass.INFRA


def test_unknown_identifier_repair_uses_deterministic_feedback() -> None:
    llm = _SequenceLLM(
        _response("SELECT missing FROM analytics.products"),
        _response(HAPPY_SQL),
    )
    executor = _SequenceExecutor(_execution())

    result = _run(llm, executor)

    assert result.terminal_state is RunState.DONE
    assert len(result.attempts) == 2
    assert result.attempts[0].failure_class is FailureClass.UNKNOWN_IDENTIFIER
    assert result.attempts[1].failure_class is None
    repair_prompt = llm.requests[1].user_prompt
    assert "unknown_identifier" in repair_prompt
    assert "Attempt: 2 of 3" in repair_prompt
    assert "analytics.products" in repair_prompt


def test_db_error_repair_and_sanitized_feedback() -> None:
    llm = _SequenceLLM(_response(HAPPY_SQL), _response(REPAIRED_SQL))
    executor = _SequenceExecutor(
        ExecutionError(
            'invalid input syntax for type integer: "secret-value" at postgresql://user:pw@db/x',
            sqlstate="22P02",
        ),
        _execution(),
    )

    result = _run(llm, executor)

    assert result.terminal_state is RunState.DONE
    assert len(result.attempts) == 2
    first = result.attempts[0]
    assert first.failure_class is FailureClass.DB_ERROR
    assert first.sanitized_error is not None
    assert "secret-value" not in first.sanitized_error
    assert "user:pw" not in first.sanitized_error
    repair_prompt = llm.requests[1].user_prompt
    assert "db_error" in repair_prompt
    assert "secret-value" not in repair_prompt
    assert "postgresql://" not in repair_prompt


def test_triage_terminal_path_never_calls_llm() -> None:
    llm = _SequenceLLM()
    executor = _SequenceExecutor()
    store = _RecordingAuditStore()

    result = _run(
        llm,
        executor,
        store=store,
        triage=lambda question: TriageDecision(
            kind=TriageKind.NEEDS_CLARIFICATION,
            detail="which metric?",
        ),
    )

    assert result.status is PipelineStatus.NEEDS_CLARIFICATION
    assert result.terminal_state is RunState.NEEDS_CLARIFICATION
    assert [event.to_state for event in result.events] == [
        RunState.RECEIVED,
        RunState.TRIAGE,
        RunState.NEEDS_CLARIFICATION,
    ]
    assert llm.requests == []
    assert store.requests[0].schema_fingerprint == ""
    assert store.outcomes[0].terminal_state is RunState.NEEDS_CLARIFICATION


def test_c0_preset_is_single_shot_even_for_repairable_failure() -> None:
    llm = _SequenceLLM(_response("SELECT missing FROM analytics.products"))
    executor = _SequenceExecutor()

    result = _run(llm, executor, config=C0_CONFIG)

    assert result.status is PipelineStatus.REJECTED_UNSAFE
    assert len(llm.requests) == 1
    assert len(result.attempts) == 1
    assert result.config.repair is False


def test_invalid_question_is_rejected_before_audit() -> None:
    store = _RecordingAuditStore()
    llm = _SequenceLLM()
    executor = _SequenceExecutor()

    with pytest.raises(ValueError, match="question"):
        run_orchestrated(
            "   ",
            target_database_url=DSN,
            llm_client=llm,
            config=C0_REPAIR_CONFIG,
            schema_snapshot=_snapshot(),
            execute=executor,
            audit_store=store,
        )

    assert store.requests == []
