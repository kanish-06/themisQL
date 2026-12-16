"""Unit tests for the unified M3 orchestrator and bounded repair loop."""

from __future__ import annotations

import itertools
from dataclasses import dataclass
from typing import Any

import pytest
from themis_core.config import (
    C0_CONFIG,
    C0_REPAIR_CONFIG,
    PipelineConfig,
    SchemaMode,
)
from themis_core.cost.plan import ExplainSummary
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
from themis_core.orchestration.stages import (
    ContextBuildResult,
    CostAssessment,
    CostVerdict,
    TriageDecision,
    TriageKind,
)
from themis_core.orchestration.state_machine import RunState
from themis_core.pipeline import PipelineStatus
from themis_core.role_settings import StatementTimeout
from themis_core.schema import (
    SchemaColumn,
    SchemaSnapshot,
    SchemaView,
    render_full_ddl,
    schema_fingerprint,
)
from themis_core.semantic.loader import load_all
from themis_core.semantic.resolver import resolve_question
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


def _c2_snapshot() -> SchemaSnapshot:
    return SchemaSnapshot(
        views=(
            SchemaView(
                name="orders",
                comment=None,
                columns=(
                    SchemaColumn(name="order_id", data_type="bigint", not_null=True, comment=None),
                    SchemaColumn(
                        name="customer_id", data_type="bigint", not_null=True, comment=None
                    ),
                    SchemaColumn(name="stat_cd", data_type="char", not_null=True, comment=None),
                    SchemaColumn(name="is_test", data_type="boolean", not_null=True, comment=None),
                ),
            ),
            SchemaView(
                name="order_items",
                comment=None,
                columns=(
                    SchemaColumn(
                        name="order_item_id", data_type="bigint", not_null=True, comment=None
                    ),
                    SchemaColumn(name="order_id", data_type="bigint", not_null=True, comment=None),
                    SchemaColumn(
                        name="product_id", data_type="bigint", not_null=True, comment=None
                    ),
                    SchemaColumn(
                        name="gross_amount_cents", data_type="bigint", not_null=True, comment=None
                    ),
                    SchemaColumn(
                        name="discount_cents", data_type="bigint", not_null=True, comment=None
                    ),
                ),
            ),
            SchemaView(
                name="refunds",
                comment=None,
                columns=(
                    SchemaColumn(name="refund_id", data_type="bigint", not_null=True, comment=None),
                    SchemaColumn(
                        name="order_item_id", data_type="bigint", not_null=True, comment=None
                    ),
                    SchemaColumn(
                        name="amount_cents", data_type="bigint", not_null=True, comment=None
                    ),
                ),
            ),
            SchemaView(
                name="customers",
                comment=None,
                columns=(
                    SchemaColumn(
                        name="customer_id", data_type="bigint", not_null=True, comment=None
                    ),
                    SchemaColumn(name="is_test", data_type="boolean", not_null=True, comment=None),
                ),
            ),
        )
    )


def _c2_context(question: str) -> ContextBuildResult:
    snapshot = _c2_snapshot()
    glossary, tables, examples = load_all()
    bindings = resolve_question(question, glossary, tables, examples)
    return ContextBuildResult(
        snapshot=snapshot,
        ddl=render_full_ddl(snapshot),
        schema_fingerprint=schema_fingerprint(snapshot),
        metric_bindings=bindings,
    )


def _run(
    llm: _SequenceLLM,
    executor: _SequenceExecutor,
    *,
    config: Any = C0_REPAIR_CONFIG,
    store: _RecordingAuditStore | None = None,
    question: str = "How many products are there?",
    **kwargs: Any,
) -> Any:
    return run_orchestrated(
        question,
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


def test_c2_conformance_violation_repairs_with_single_validate_per_attempt() -> None:
    store = _RecordingAuditStore()
    violating_sql = """
        SELECT SUM(oi.gross_amount_cents - oi.discount_cents) / 100.0 AS net_revenue
        FROM analytics.order_items AS oi
        JOIN analytics.orders AS o ON o.order_id = oi.order_id
    """
    compliant_sql = """
        SELECT SUM(oi.gross_amount_cents - oi.discount_cents) / 100.0 AS net_revenue
        FROM analytics.order_items AS oi
        JOIN analytics.orders AS o ON o.order_id = oi.order_id
        WHERE o.stat_cd IN ('C', 'S') AND o.is_test = false
    """
    llm = _SequenceLLM(_response(violating_sql), _response(compliant_sql))
    executor = _SequenceExecutor(_execution())
    config = PipelineConfig(
        schema_mode=SchemaMode.PRUNED,
        glossary=True,
        repair=True,
    )

    result = _run(
        llm,
        executor,
        config=config,
        context_builder=_c2_context,
        store=store,
        question="What was net revenue?",
    )

    assert result.status is PipelineStatus.ANSWERED
    assert result.terminal_state is RunState.DONE
    assert len(llm.requests) == 2
    assert len(result.attempts) == 2
    first = result.attempts[0]
    assert first.failure_class is FailureClass.POLICY_SCOPE
    assert first.sanitized_error is not None
    assert "Conformance violation" in first.sanitized_error
    assert result.attempts[1].failure_class is None
    assert "Conformance violation" in llm.requests[1].user_prompt
    assert "Attempt: 2 of 3" in llm.requests[1].user_prompt
    assert [event.to_state for event in result.events] == [
        RunState.RECEIVED,
        RunState.TRIAGE,
        RunState.CONTEXT_BUILD,
        RunState.GENERATE,
        RunState.VALIDATE,
        RunState.GENERATE,
        RunState.VALIDATE,
        RunState.COST_CHECK,
        RunState.EXECUTE,
        RunState.PRESENT,
        RunState.DONE,
    ]
    validate_events = [event for event in result.events if event.to_state is RunState.VALIDATE]
    assert [event.attempt_number for event in validate_events] == [1, 2]
    assert store.outcomes[0].terminal_state is RunState.DONE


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


class _SequenceCostHook:
    def __init__(self, *assessments: CostAssessment) -> None:
        self._assessments = list(assessments)
        self.calls: list[tuple[object, int]] = []

    def __call__(
        self,
        question: str,
        validated: object,
        snapshot: SchemaSnapshot,
        attempt_number: int,
    ) -> CostAssessment:
        self.calls.append((validated, attempt_number))
        if not self._assessments:
            raise AssertionError("unexpected cost hook call")
        return self._assessments.pop(0)


def _explain_summary() -> ExplainSummary:
    return ExplainSummary(
        root_node_type="Nested Loop",
        root_total_cost=500_000.0,
        root_plan_rows=1_000_000.0,
        max_plan_rows=1_000_000.0,
        max_scan_rows=50_000.0,
        node_count=4,
        plan_digest="a" * 64,
    )


def _cost_assessment(
    verdict: CostVerdict,
    *,
    reason: str = "",
    warnings: tuple[str, ...] = (),
    hints: tuple[str, ...] = (),
) -> CostAssessment:
    return CostAssessment(
        verdict=verdict,
        reason=reason,
        plan_digest="a" * 64,
        estimated_rows=1_000_000,
        warnings=warnings,
        hints=hints,
        explain_summary=_explain_summary(),
        payload={"explain_summary": _explain_summary().to_dict()},
    )


def _cost_gate_config(*, repair: bool) -> PipelineConfig:
    return PipelineConfig(
        schema_mode=SchemaMode.FULL_DDL,
        glossary=False,
        repair=repair,
        cost_gate=True,
    )


def test_cost_red_repairs_with_deterministic_hints_and_single_cost_check_per_attempt() -> None:
    store = _RecordingAuditStore()
    hint = "Add an explicit join condition between the joined tables."
    red = _cost_assessment(
        CostVerdict.RED,
        reason="cartesian join: nested loop has no join condition",
        hints=(hint,),
    )
    green = _cost_assessment(CostVerdict.GREEN, reason="")
    hook = _SequenceCostHook(red, green)
    llm = _SequenceLLM(_response(HAPPY_SQL), _response(REPAIRED_SQL))
    executor = _SequenceExecutor(_execution())

    result = _run(
        llm,
        executor,
        config=_cost_gate_config(repair=True),
        store=store,
        cost_check=hook,
    )

    assert result.status is PipelineStatus.ANSWERED
    assert result.terminal_state is RunState.DONE
    assert len(llm.requests) == 2
    assert len(result.attempts) == 2
    first = result.attempts[0]
    assert first.failure_class is FailureClass.COST_RED
    assert first.explain_summary == _explain_summary().to_dict()
    assert hook.calls[0][1] == 1
    assert hook.calls[1][1] == 2
    # Cost hook receives a guardrail-minted ValidatedSQL object.
    validated_arg = hook.calls[0][0]
    assert isinstance(validated_arg, ValidatedSQL)
    repair_prompt = llm.requests[1].user_prompt
    assert "cost_red" in repair_prompt
    assert hint in repair_prompt
    assert "Attempt: 2 of 3" in repair_prompt
    assert [event.to_state for event in result.events] == [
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
    cost_events = [event for event in result.events if event.to_state is RunState.COST_CHECK]
    assert [event.attempt_number for event in cost_events] == [1, 2]
    assert result.explain_summary == _explain_summary().to_dict()
    assert store.attempts[0].explain_summary == _explain_summary().to_dict()
    assert store.outcomes[0].explain_summary == _explain_summary().to_dict()


def test_cost_red_without_repair_rejects_cleanly_with_diagnostics() -> None:
    store = _RecordingAuditStore()
    hint = "Add a selective WHERE filter on the scanned relation."
    red = _cost_assessment(
        CostVerdict.RED,
        reason="estimated total cost exceeds max_total_cost",
        hints=(hint,),
    )
    hook = _SequenceCostHook(red)
    llm = _SequenceLLM(_response(HAPPY_SQL))
    executor = _SequenceExecutor()

    result = _run(
        llm,
        executor,
        config=_cost_gate_config(repair=False),
        store=store,
        cost_check=hook,
    )

    assert result.status is PipelineStatus.REJECTED_COST
    assert result.terminal_state is RunState.REJECTED_COST
    assert result.error_code == "cost_red"
    assert result.error is not None
    assert hint in result.error
    assert result.explain_summary == _explain_summary().to_dict()
    assert len(llm.requests) == 1
    assert executor.calls == []
    assert [event.to_state for event in result.events] == [
        RunState.RECEIVED,
        RunState.TRIAGE,
        RunState.CONTEXT_BUILD,
        RunState.GENERATE,
        RunState.VALIDATE,
        RunState.COST_CHECK,
        RunState.REJECTED_COST,
    ]
    assert result.events[-1].payload["failure_class"] == "cost_red"
    assert result.events[-1].payload["error_code"] == "cost_red"
    assert store.attempts[0].failure_class is FailureClass.COST_RED
    assert store.attempts[0].explain_summary == _explain_summary().to_dict()
    assert store.outcomes[0].terminal_state is RunState.REJECTED_COST
    assert store.outcomes[0].error_code == "cost_red"
    assert store.outcomes[0].explain_summary == _explain_summary().to_dict()


def test_cost_red_with_exhausted_budget_terminates_in_rejected_cost() -> None:
    red = _cost_assessment(CostVerdict.RED, reason="cartesian join", hints=("Add a join.",))
    hook = _SequenceCostHook(red)
    llm = _SequenceLLM(_response(HAPPY_SQL))
    executor = _SequenceExecutor()

    result = _run(
        llm,
        executor,
        config=_cost_gate_config(repair=True),
        cost_check=hook,
        max_generation_attempts=1,
    )

    assert result.terminal_state is RunState.REJECTED_COST
    assert len(llm.requests) == 1
    assert executor.calls == []
    assert result.events[-1].payload["repair_reason"] == "budget_exhausted"


def test_cost_yellow_warning_routes_to_done_with_warnings() -> None:
    store = _RecordingAuditStore()
    warning = "cost_warning_large_seq_scan: unfiltered sequential scan on orders"
    yellow = _cost_assessment(CostVerdict.YELLOW, warnings=(warning,))
    hook = _SequenceCostHook(yellow)
    llm = _SequenceLLM(_response(HAPPY_SQL))
    executor = _SequenceExecutor(_execution())

    result = _run(
        llm,
        executor,
        config=_cost_gate_config(repair=False),
        store=store,
        cost_check=hook,
    )

    assert result.status is PipelineStatus.ANSWERED
    assert result.terminal_state is RunState.DONE_WITH_WARNINGS
    assert result.warnings == (warning,)
    assert result.attempts[0].failure_class is None
    assert result.attempts[0].explain_summary == _explain_summary().to_dict()
    assert [event.to_state for event in result.events] == [
        RunState.RECEIVED,
        RunState.TRIAGE,
        RunState.CONTEXT_BUILD,
        RunState.GENERATE,
        RunState.VALIDATE,
        RunState.COST_CHECK,
        RunState.EXECUTE,
        RunState.PRESENT,
        RunState.DONE_WITH_WARNINGS,
    ]
    assert store.outcomes[0].terminal_state is RunState.DONE_WITH_WARNINGS
    assert warning in store.outcomes[0].warnings
    assert store.outcomes[0].explain_summary == _explain_summary().to_dict()


def test_default_presenter_grounds_summary_and_persists_answer_payload() -> None:
    store = _RecordingAuditStore()
    llm = _SequenceLLM(_response(HAPPY_SQL))
    executor = _SequenceExecutor(_execution())

    result = _run(llm, executor, store=store)

    assert result.summary == "The query returned 1 row: `product_count` = 160."
    assert result.grounding is not None
    assert result.grounding["passed"] is True
    assert result.answer_payload is not None
    assert store.outcomes[0].answer_payload == result.answer_payload
    payload = result.answer_payload
    assert payload["request_id"] == result.request_id
    assert payload["audit_id"] == result.request_id
    assert payload["replay_endpoint"] == f"/ask/{result.request_id}/replay"
    assert payload["summary"] == result.summary
    assert payload["grounding"] == result.grounding
    assert payload["validated_sql"] == result.validated_sql
    assert payload["columns"] == ["product_count"]
    assert payload["rows"] == [[160]]
    assert payload["assumptions"] == list(result.assumptions)
    assert payload["warnings"] == list(result.warnings)
    assert payload["attempts_used"] == len(result.attempts)
    assert payload["config_label"] == "C0_REPAIR"
