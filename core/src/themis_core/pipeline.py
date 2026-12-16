"""Shared orchestration pipeline entry points.

``run_pipeline`` is the M3 production path used by ``POST /ask`` and the
evaluation runner. It runs the typed state machine, bounded repair loop, event
stream and optional audit store. ``run_c0`` is the single-shot compatibility
wrapper (``repair=False``) used by the frozen C0 baseline.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from enum import StrEnum
from typing import Any

from themis_llm import LLMClient

from themis_core.config import C0_CONFIG, PipelineConfig
from themis_core.executor import DEFAULT_MAX_ROWS, ExecutionResult
from themis_core.guardrails import GuardrailReport
from themis_core.orchestration.attempts import AttemptRecord
from themis_core.orchestration.audit import AuditStore
from themis_core.orchestration.events import EventSink, TransitionEvent
from themis_core.orchestration.repair import (
    DEFAULT_MAX_GENERATION_ATTEMPTS,
    DEFAULT_REPAIR_WALL_CLOCK_SECONDS,
)
from themis_core.orchestration.stages import (
    ContextBuilder,
    CostCheckHook,
    Presenter,
    TriageHook,
)
from themis_core.orchestration.state_machine import RunState
from themis_core.role_settings import StatementTimeout
from themis_core.schema import SchemaSnapshot

ExecuteReadOnly = Callable[..., ExecutionResult]


@dataclass(frozen=True, slots=True)
class DriftCheckConfig:
    """Configuration for schema drift detection."""

    app_database_url: str | None = None
    check_at_startup: bool = True
    check_pre_execution: bool = True
    fail_on_drift: bool = False


class PipelineStatus(StrEnum):
    """Legacy coarse terminal outcomes retained for API compatibility."""

    ANSWERED = "answered"
    NEEDS_CLARIFICATION = "needs_clarification"
    REJECTED_UNSAFE = "rejected_unsafe"
    OUT_OF_SCOPE = "out_of_scope"
    REJECTED_COST = "rejected_cost"
    FAILED = "error"


@dataclass(frozen=True, slots=True)
class PipelineResult:
    """One orchestrated request plus provenance for the caller.

    The legacy ``status`` field stays coarse for existing clients. New callers
    should use ``terminal_state`` plus ``request_id``, ``attempts``, ``events``
    and ``warnings`` for exact lifecycle information.
    """

    question: str
    status: PipelineStatus
    sql: str | None
    tables_used: tuple[str, ...]
    assumptions: tuple[str, ...]
    columns: tuple[str, ...]
    rows: tuple[tuple[Any, ...], ...]
    truncated: bool
    row_count: int
    llm_latency_ms: float
    execution_latency_ms: float | None
    total_latency_ms: float
    schema_fingerprint: str
    prompt_hash: str
    model: str
    base_url_host: str
    config: PipelineConfig
    statement_timeout: str
    max_rows: int
    validated_sql: str | None = None
    guardrail_report: GuardrailReport | None = None
    error: str | None = None
    error_code: str | None = None
    request_id: str = ""
    terminal_state: RunState | None = None
    attempts: tuple[AttemptRecord, ...] = ()
    events: tuple[TransitionEvent, ...] = ()
    warnings: tuple[str, ...] = ()
    explain_summary: dict[str, Any] | None = None
    summary: str | None = None
    grounding: dict[str, Any] | None = None
    metric_bindings: dict[str, Any] | None = None
    clarification: dict[str, Any] | None = None
    answer_payload: dict[str, Any] | None = None


C0Runner = Callable[..., PipelineResult]


def run_pipeline(
    question: str,
    *,
    target_database_url: str,
    llm_client: LLMClient,
    config: PipelineConfig = C0_CONFIG,
    max_rows: int = DEFAULT_MAX_ROWS,
    statement_timeout: StatementTimeout | str | None = None,
    schema_snapshot: SchemaSnapshot | None = None,
    app_database_url: str | None = None,
    execute: ExecuteReadOnly | None = None,
    request_id: str | None = None,
    audit_store: AuditStore | None = None,
    event_sink: EventSink | None = None,
    triage: TriageHook | None = None,
    context_builder: ContextBuilder | None = None,
    cost_check: CostCheckHook | None = None,
    presenter: Presenter | None = None,
    max_generation_attempts: int = DEFAULT_MAX_GENERATION_ATTEMPTS,
    wall_clock_seconds: float = DEFAULT_REPAIR_WALL_CLOCK_SECONDS,
    infra_max_attempts: int = 3,
    infra_base_backoff_seconds: float = 0.25,
    sleep: Callable[[float], None] | None = None,
    repair_clock: Callable[[], float] | None = None,
    drift_check: DriftCheckConfig | None = None,
) -> PipelineResult:
    """Run the unified M3 pipeline for one question.

    Imports the orchestrator lazily so ``pipeline`` remains the public result
    model module without a circular import at load time.
    """

    from themis_core.orchestration.orchestrator import run_orchestrated

    kwargs: dict[str, Any] = {}
    if sleep is not None:
        kwargs["sleep"] = sleep
    if drift_check is not None:
        kwargs["drift_check"] = drift_check
    return run_orchestrated(
        question,
        target_database_url=target_database_url,
        llm_client=llm_client,
        config=config,
        max_rows=max_rows,
        statement_timeout=statement_timeout,
        schema_snapshot=schema_snapshot,
        app_database_url=app_database_url,
        execute=execute,
        request_id=request_id,
        audit_store=audit_store,
        event_sink=event_sink,
        triage=triage,
        context_builder=context_builder,
        cost_check=cost_check,
        presenter=presenter,
        max_generation_attempts=max_generation_attempts,
        wall_clock_seconds=wall_clock_seconds,
        infra_max_attempts=infra_max_attempts,
        infra_base_backoff_seconds=infra_base_backoff_seconds,
        repair_clock=repair_clock,
        **kwargs,
    )


def run_c0(
    question: str,
    *,
    target_database_url: str,
    llm_client: LLMClient,
    max_rows: int = DEFAULT_MAX_ROWS,
    statement_timeout: StatementTimeout | str | None = None,
    schema_snapshot: SchemaSnapshot | None = None,
    execute: ExecuteReadOnly | None = None,
    request_id: str | None = None,
    audit_store: AuditStore | None = None,
    event_sink: EventSink | None = None,
    app_database_url: str | None = None,
) -> PipelineResult:
    """Run the frozen C0 preset: one generation and no repair loop."""

    return run_pipeline(
        question,
        target_database_url=target_database_url,
        llm_client=llm_client,
        config=C0_CONFIG,
        max_rows=max_rows,
        statement_timeout=statement_timeout,
        schema_snapshot=schema_snapshot,
        execute=execute,
        request_id=request_id,
        audit_store=audit_store,
        event_sink=event_sink,
        app_database_url=app_database_url,
    )
