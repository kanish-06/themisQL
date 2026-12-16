"""Unified M3 request orchestrator.

The orchestrator is the only place that sequences triage, context building,
generation, validation, cost checking, execution and presentation. Stage hooks
are replaceable; the transition table, repair ledger, event stream, audit
persistence and safety boundaries are not.

Raw model SQL never reaches the executor. Repair feedback is sanitized and
``POLICY_HARD`` failures are never fed back to the model.
"""

from __future__ import annotations

import hashlib
import json
import time
from collections.abc import Callable
from dataclasses import replace
from typing import Any
from uuid import uuid4

from themis_llm import (
    LLMClient,
    LLMConfigurationError,
    LLMRequest,
    LLMRequestError,
    LLMResponse,
    LLMResponseError,
    build_c0_prompts,
    build_repair_prompts,
)

from themis_core.config import C0_CONFIG, PipelineConfig, SchemaMode
from themis_core.cost.gate import CostGateStage
from themis_core.executor import (
    DEFAULT_MAX_ROWS,
    ExecutionError,
    ExecutionResult,
    execute_readonly,
)
from themis_core.guardrails import GuardrailRejection, GuardrailReport, ValidatedSQL, validate_sql
from themis_core.index import check_drift_pre_execution
from themis_core.orchestration.attempts import AttemptRecord
from themis_core.orchestration.audit import (
    AuditOutcomeRecord,
    AuditRequestRecord,
    AuditStore,
    NullAuditStore,
)
from themis_core.orchestration.events import EventSink, TransitionEvent, utcnow
from themis_core.orchestration.failures import (
    Failure,
    FailureClass,
    classify_execution_error,
    classify_guardrail_rejection,
    failure_for_class,
)
from themis_core.orchestration.repair import (
    DEFAULT_MAX_GENERATION_ATTEMPTS,
    DEFAULT_REPAIR_WALL_CLOCK_SECONDS,
    RepairLedger,
)
from themis_core.orchestration.stages import (
    ContextBuilder,
    CostAssessment,
    CostCheckHook,
    CostVerdict,
    FullDdlContextBuilder,
    GlossaryAwareContextBuilder,
    NoOpTriage,
    PassThroughCostCheck,
    Presenter,
    PrunedContextBuilder,
    TriageHook,
    TriageKind,
    execution_presentation_input,
)
from themis_core.orchestration.state_machine import RunState, StateMachine
from themis_core.pipeline import DriftCheckConfig, PipelineResult, PipelineStatus
from themis_core.presenter import (
    GroundedPresenter,
    build_answer_payload,
    build_clarification,
    metric_bindings_to_dict,
)
from themis_core.role_settings import StatementTimeout, load_statement_timeout
from themis_core.schema import SchemaSnapshot
from themis_core.semantic.conformance import check_conformance, conformance_to_failure

DEFAULT_INFRA_MAX_ATTEMPTS = 3
DEFAULT_INFRA_BASE_BACKOFF_SECONDS = 0.25
ExecuteReadOnly = Callable[..., ExecutionResult]


def run_orchestrated(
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
    infra_max_attempts: int = DEFAULT_INFRA_MAX_ATTEMPTS,
    infra_base_backoff_seconds: float = DEFAULT_INFRA_BASE_BACKOFF_SECONDS,
    sleep: Callable[[float], None] = time.sleep,
    repair_clock: Callable[[], float] | None = None,
    drift_check: DriftCheckConfig | None = None,
) -> PipelineResult:
    """Run one question through the full M3 orchestration pipeline."""

    if not question.strip():
        raise ValueError("question must not be empty")
    if max_rows < 1:
        raise ValueError("max_rows must be at least 1")
    if infra_max_attempts < 1:
        raise ValueError("infra_max_attempts must be at least 1")
    if infra_base_backoff_seconds < 0:
        raise ValueError("infra_base_backoff_seconds must not be negative")

    started = time.perf_counter()
    resolved_request_id = request_id or str(uuid4())
    audit = audit_store or NullAuditStore()
    timeout = (
        statement_timeout
        if isinstance(statement_timeout, StatementTimeout)
        else load_statement_timeout(statement_timeout)
    )
    executor = execute if execute is not None else execute_readonly
    triage_hook = triage or NoOpTriage()
    if context_builder is not None:
        context_hook = context_builder
    elif config.glossary and app_database_url:
        context_hook = GlossaryAwareContextBuilder(
            target_database_url,
            app_database_url,
            snapshot=schema_snapshot,
        )
    elif config.schema_mode is SchemaMode.PRUNED and app_database_url:
        context_hook = PrunedContextBuilder(
            target_database_url,
            app_database_url,
            snapshot=schema_snapshot,
        )
    else:
        context_hook = FullDdlContextBuilder(
            target_database_url,
            snapshot=schema_snapshot,
        )
    if cost_check is not None:
        cost_hook = cost_check
    elif config.cost_gate:
        cost_hook = CostGateStage(target_database_url, statement_timeout=timeout)
    else:
        cost_hook = PassThroughCostCheck()
    presenter_hook = presenter or GroundedPresenter()
    model = str(getattr(llm_client, "model", "unknown"))
    base_url_host = str(getattr(llm_client, "base_url_host", "unknown"))

    triage_decision = triage_hook(question)

    # Schema drift check (pre-execution) for PRUNED mode
    drift_warnings: list[str] = []
    if drift_check is not None and drift_check.app_database_url and drift_check.check_pre_execution:
        drift_result = check_drift_pre_execution(
            target_database_url,
            drift_check.app_database_url,
            schema_mode=config.schema_mode.value,
        )
        if drift_result.is_drifted:
            warning = f"Schema drift detected: {drift_result.message}"
            drift_warnings.append(warning)
            if drift_check.fail_on_drift:
                from themis_core.index import DriftError

                raise DriftError(warning)

    if triage_decision.kind is not TriageKind.DATA_QUESTION:
        terminal = (
            RunState.NEEDS_CLARIFICATION
            if triage_decision.kind is TriageKind.NEEDS_CLARIFICATION
            else RunState.OUT_OF_SCOPE
        )
        audit.start_request(
            AuditRequestRecord(
                request_id=resolved_request_id,
                question=question,
                config=_config_dict(config, max_generation_attempts, wall_clock_seconds),
                schema_mode=config.schema_mode.value,
                schema_fingerprint="",
                prompt_hash="",
                model=model,
                base_url_host=base_url_host,
                statement_timeout=timeout.raw,
                max_rows=max_rows,
            )
        )
        machine = _machine(resolved_request_id, audit, event_sink)
        machine.start()
        machine.transition(
            RunState.TRIAGE,
            detail=triage_decision.detail or "triage complete",
            payload={"triage": triage_decision.kind.value},
        )
        machine.transition(terminal, detail=triage_decision.detail)
        status = (
            PipelineStatus.NEEDS_CLARIFICATION
            if terminal is RunState.NEEDS_CLARIFICATION
            else PipelineStatus.OUT_OF_SCOPE
        )
        return _finish(
            question=question,
            status=status,
            terminal=terminal,
            machine=machine,
            audit=audit,
            request_id=resolved_request_id,
            config=config,
            max_rows=max_rows,
            timeout=timeout,
            schema_fingerprint="",
            prompt_hash="",
            model=model,
            base_url_host=base_url_host,
            started=started,
            llm_latency_ms=0.0,
            execution_latency_ms=None,
            attempts=(),
            response=None,
            execution=None,
            validated=None,
            guardrail_report=None,
            error=triage_decision.detail or None,
            error_code=None,
            warnings=(),
            drift_warnings=(),
        )

    context = context_hook(question)
    metric_bindings_payload = metric_bindings_to_dict(context.metric_bindings)
    initial_prompt = build_c0_prompts(question, context.ddl)
    initial_prompt_hash = _hash_prompt(
        initial_prompt.system_prompt,
        initial_prompt.user_prompt,
    )
    audit.start_request(
        AuditRequestRecord(
            request_id=resolved_request_id,
            question=question,
            config=_config_dict(config, max_generation_attempts, wall_clock_seconds),
            schema_mode=config.schema_mode.value,
            schema_fingerprint=context.schema_fingerprint,
            prompt_hash=initial_prompt_hash,
            model=model,
            base_url_host=base_url_host,
            statement_timeout=timeout.raw,
            max_rows=max_rows,
        )
    )
    machine = _machine(resolved_request_id, audit, event_sink)
    machine.start()
    machine.transition(RunState.TRIAGE, detail="triage complete")
    machine.transition(
        RunState.CONTEXT_BUILD,
        detail="full DDL context built",
        payload={"schema_fingerprint": context.schema_fingerprint},
    )

    ledger = RepairLedger(
        max_attempts=max_generation_attempts,
        wall_clock_seconds=wall_clock_seconds,
        clock=repair_clock,
    )
    attempts: list[AttemptRecord] = []
    prompt: LLMRequest = initial_prompt
    attempt_number = 1
    llm_latency_total = 0.0
    execution_latency_total = 0.0
    last_failure: Failure | None = None
    warnings: list[str] = []

    while True:
        if attempt_number == 1:
            machine.transition(
                RunState.GENERATE,
                attempt_number=attempt_number,
                detail="initial generation",
            )
        else:
            assert last_failure is not None
            machine.transition(
                RunState.GENERATE,
                attempt_number=attempt_number,
                detail=f"repair generation after {last_failure.class_name}",
                payload={"failure_class": last_failure.class_name},
            )

        prompt_hash = _hash_prompt(prompt.system_prompt, prompt.user_prompt)
        attempt_started = time.perf_counter()
        llm_started = time.perf_counter()
        try:
            response = _generate_with_infra_retries(
                llm_client,
                prompt,
                max_attempts=infra_max_attempts,
                base_backoff_seconds=infra_base_backoff_seconds,
                sleep=sleep,
            )
        except LLMConfigurationError:
            raise
        except (LLMRequestError, LLMResponseError) as exc:
            llm_latency_ms = (time.perf_counter() - llm_started) * 1000.0
            llm_latency_total += llm_latency_ms
            error_code = (
                "llm_http_error" if isinstance(exc, LLMRequestError) else "llm_invalid_output"
            )
            failure = failure_for_class(
                FailureClass.INFRA,
                str(exc),
                error_code=error_code,
                transient=True,
            )
            attempt = AttemptRecord(
                request_id=resolved_request_id,
                attempt_number=attempt_number,
                prompt_hash=prompt_hash,
                raw_sql=None,
                failure_class=failure.failure_class,
                sanitized_error=failure.sanitized_error,
                latency_ms=(time.perf_counter() - attempt_started) * 1000.0,
                llm_latency_ms=llm_latency_ms,
            )
            attempts.append(attempt)
            audit.record_attempt(attempt)
            machine.transition(
                RunState.FAILED_UNREPAIRABLE,
                attempt_number=attempt_number,
                detail=failure.sanitized_error,
                payload={"failure_class": failure.class_name, "error_code": error_code},
            )
            return _finish(
                question=question,
                status=PipelineStatus.FAILED,
                terminal=RunState.FAILED_UNREPAIRABLE,
                machine=machine,
                audit=audit,
                request_id=resolved_request_id,
                config=config,
                max_rows=max_rows,
                timeout=timeout,
                schema_fingerprint=context.schema_fingerprint,
                prompt_hash=initial_prompt_hash,
                model=model,
                base_url_host=base_url_host,
                started=started,
                llm_latency_ms=llm_latency_total,
                execution_latency_ms=None,
                attempts=tuple(attempts),
                response=None,
                execution=None,
                validated=None,
                guardrail_report=None,
                error=failure.sanitized_error,
                error_code=error_code,
                warnings=(),
                drift_warnings=(),
                metric_bindings=metric_bindings_payload,
            )

        llm_latency_ms = (time.perf_counter() - llm_started) * 1000.0
        llm_latency_total += llm_latency_ms
        raw_sql = response.sql

        if raw_sql is None:
            attempt = AttemptRecord(
                request_id=resolved_request_id,
                attempt_number=attempt_number,
                prompt_hash=prompt_hash,
                raw_sql=None,
                latency_ms=(time.perf_counter() - attempt_started) * 1000.0,
                llm_latency_ms=llm_latency_ms,
            )
            attempts.append(attempt)
            audit.record_attempt(attempt)
            machine.transition(
                RunState.NEEDS_CLARIFICATION,
                attempt_number=attempt_number,
                detail="model returned no SQL",
            )
            return _finish(
                question=question,
                status=PipelineStatus.NEEDS_CLARIFICATION,
                terminal=RunState.NEEDS_CLARIFICATION,
                machine=machine,
                audit=audit,
                request_id=resolved_request_id,
                config=config,
                max_rows=max_rows,
                timeout=timeout,
                schema_fingerprint=context.schema_fingerprint,
                prompt_hash=initial_prompt_hash,
                model=model,
                base_url_host=base_url_host,
                started=started,
                llm_latency_ms=llm_latency_total,
                execution_latency_ms=None,
                attempts=tuple(attempts),
                response=response,
                execution=None,
                validated=None,
                guardrail_report=None,
                error=None,
                error_code=None,
                warnings=(),
                drift_warnings=(),
                metric_bindings=metric_bindings_payload,
            )

        if ledger.is_duplicate(raw_sql):
            duplicate = failure_for_class(
                FailureClass.PARSE_ERROR,
                "duplicate normalized SQL attempt",
                error_code="duplicate_sql_attempt",
            )
            duplicate = replace(duplicate, repairable=False, max_repairs=0)
            attempt = AttemptRecord(
                request_id=resolved_request_id,
                attempt_number=attempt_number,
                prompt_hash=prompt_hash,
                raw_sql=raw_sql,
                failure_class=duplicate.failure_class,
                sanitized_error=duplicate.sanitized_error,
                latency_ms=(time.perf_counter() - attempt_started) * 1000.0,
                llm_latency_ms=llm_latency_ms,
            )
            attempts.append(attempt)
            audit.record_attempt(attempt)
            machine.transition(
                RunState.FAILED_UNREPAIRABLE,
                attempt_number=attempt_number,
                detail=duplicate.sanitized_error,
                payload={
                    "failure_class": duplicate.class_name,
                    "error_code": "duplicate_sql_attempt",
                },
            )
            return _finish(
                question=question,
                status=PipelineStatus.FAILED,
                terminal=RunState.FAILED_UNREPAIRABLE,
                machine=machine,
                audit=audit,
                request_id=resolved_request_id,
                config=config,
                max_rows=max_rows,
                timeout=timeout,
                schema_fingerprint=context.schema_fingerprint,
                prompt_hash=initial_prompt_hash,
                model=model,
                base_url_host=base_url_host,
                started=started,
                llm_latency_ms=llm_latency_total,
                execution_latency_ms=None,
                attempts=tuple(attempts),
                response=response,
                execution=None,
                validated=None,
                guardrail_report=None,
                error=duplicate.sanitized_error,
                error_code="duplicate_sql_attempt",
                warnings=(),
                drift_warnings=(),
                metric_bindings=metric_bindings_payload,
            )

        sql_fingerprint = ledger.record_attempt(attempt_number, raw_sql)
        machine.transition(
            RunState.VALIDATE,
            attempt_number=attempt_number,
            detail="validating candidate SQL",
        )

        try:
            validated = validate_sql(raw_sql, context.snapshot, max_rows=max_rows)
        except GuardrailRejection as exc:
            failure = classify_guardrail_rejection(exc)
            last_failure = failure
            attempt = AttemptRecord(
                request_id=resolved_request_id,
                attempt_number=attempt_number,
                prompt_hash=prompt_hash,
                raw_sql=raw_sql,
                failure_class=failure.failure_class,
                sanitized_error=failure.sanitized_error,
                guardrail_report=exc.report.to_dict() if exc.report is not None else None,
                latency_ms=(time.perf_counter() - attempt_started) * 1000.0,
                prompt_tokens=None,
                completion_tokens=None,
                sql_fingerprint=sql_fingerprint,
                security_event=failure.security_event,
                llm_latency_ms=llm_latency_ms,
            )
            attempts.append(attempt)
            audit.record_attempt(attempt)

            if failure.security_event:
                machine.transition(
                    RunState.REJECTED_UNSAFE,
                    attempt_number=attempt_number,
                    detail=failure.sanitized_error,
                    security_event=True,
                    payload={
                        "failure_class": failure.class_name,
                        "error_code": failure.error_code,
                    },
                )
                return _finish(
                    question=question,
                    status=PipelineStatus.REJECTED_UNSAFE,
                    terminal=RunState.REJECTED_UNSAFE,
                    machine=machine,
                    audit=audit,
                    request_id=resolved_request_id,
                    config=config,
                    max_rows=max_rows,
                    timeout=timeout,
                    schema_fingerprint=context.schema_fingerprint,
                    prompt_hash=initial_prompt_hash,
                    model=model,
                    base_url_host=base_url_host,
                    started=started,
                    llm_latency_ms=llm_latency_total,
                    execution_latency_ms=None,
                    attempts=tuple(attempts),
                    response=response,
                    execution=None,
                    validated=None,
                    guardrail_report=exc.report,
                    error=failure.sanitized_error,
                    error_code=failure.error_code,
                    warnings=(),
                    drift_warnings=(),
                    metric_bindings=metric_bindings_payload,
                )

            decision = ledger.reserve_repair(failure, attempt_number=attempt_number)
            if config.repair and decision.allowed:
                prompt = build_repair_prompts(
                    question,
                    raw_sql,
                    failure.class_name,
                    failure.sanitized_error,
                    context.ddl,
                    attempt_number=attempt_number + 1,
                    max_attempts=max_generation_attempts,
                )
                attempt_number += 1
                continue

            terminal = _guardrail_terminal(failure)
            status = PipelineStatus.REJECTED_UNSAFE
            machine.transition(
                terminal,
                attempt_number=attempt_number,
                detail=failure.sanitized_error,
                payload={
                    "failure_class": failure.class_name,
                    "error_code": failure.error_code,
                    "repair_reason": decision.reason.value,
                },
            )
            return _finish(
                question=question,
                status=status,
                terminal=terminal,
                machine=machine,
                audit=audit,
                request_id=resolved_request_id,
                config=config,
                max_rows=max_rows,
                timeout=timeout,
                schema_fingerprint=context.schema_fingerprint,
                prompt_hash=initial_prompt_hash,
                model=model,
                base_url_host=base_url_host,
                started=started,
                llm_latency_ms=llm_latency_total,
                execution_latency_ms=None,
                attempts=tuple(attempts),
                response=response,
                execution=None,
                validated=None,
                guardrail_report=exc.report,
                error=failure.sanitized_error,
                error_code=failure.error_code,
                warnings=(),
                drift_warnings=(),
                metric_bindings=metric_bindings_payload,
            )

        assert isinstance(validated, ValidatedSQL)

        # M5: Conformance check against metric bindings (only if glossary enabled).
        # This runs inside the single VALIDATE state entered above for this attempt.
        if config.glossary and context.metric_bindings is not None:
            conformance_report = check_conformance(
                validated.sql,
                context.metric_bindings,
                context.snapshot,
            )
            if conformance_report.has_failures():
                conformance_failure = conformance_to_failure(conformance_report)
                assert conformance_failure is not None, (
                    "conformance_to_failure should not return None when report has failures"
                )
                failure = conformance_failure
                last_failure = failure
                attempt = AttemptRecord(
                    request_id=resolved_request_id,
                    attempt_number=attempt_number,
                    prompt_hash=prompt_hash,
                    raw_sql=raw_sql,
                    validated_sql=validated.sql,
                    failure_class=failure.failure_class,
                    sanitized_error=failure.sanitized_error,
                    guardrail_report=validated.report.to_dict(),
                    latency_ms=(time.perf_counter() - attempt_started) * 1000.0,
                    sql_fingerprint=sql_fingerprint,
                    llm_latency_ms=llm_latency_ms,
                )
                attempts.append(attempt)
                audit.record_attempt(attempt)

                decision = ledger.reserve_repair(failure, attempt_number=attempt_number)
                if config.repair and decision.allowed:
                    prompt = build_repair_prompts(
                        question,
                        raw_sql,
                        failure.class_name,
                        failure.sanitized_error,
                        context.ddl,
                        attempt_number=attempt_number + 1,
                        max_attempts=max_generation_attempts,
                    )
                    attempt_number += 1
                    continue

                machine.transition(
                    RunState.REJECTED_UNSAFE,
                    attempt_number=attempt_number,
                    detail=failure.sanitized_error,
                    payload={
                        "failure_class": failure.class_name,
                        "error_code": failure.error_code,
                        "repair_reason": decision.reason.value,
                    },
                )
                return _finish(
                    question=question,
                    status=PipelineStatus.REJECTED_UNSAFE,
                    terminal=RunState.REJECTED_UNSAFE,
                    machine=machine,
                    audit=audit,
                    request_id=resolved_request_id,
                    config=config,
                    max_rows=max_rows,
                    timeout=timeout,
                    schema_fingerprint=context.schema_fingerprint,
                    prompt_hash=initial_prompt_hash,
                    model=model,
                    base_url_host=base_url_host,
                    started=started,
                    llm_latency_ms=llm_latency_total,
                    execution_latency_ms=None,
                    attempts=tuple(attempts),
                    response=response,
                    execution=None,
                    validated=validated,
                    guardrail_report=validated.report,
                    error=failure.sanitized_error,
                    error_code=failure.error_code,
                    warnings=(),
                    drift_warnings=(),
                    metric_bindings=metric_bindings_payload,
                )

        machine.transition(
            RunState.COST_CHECK,
            attempt_number=attempt_number,
            detail=(
                "checking query plan cost with read-only EXPLAIN"
                if config.cost_gate
                else "cost check pass-through"
            ),
        )
        assessment = cost_hook(
            question,
            validated,
            context.snapshot,
            attempt_number,
        )
        explain_summary_payload = _explain_summary_dict(assessment)
        cost_warnings = (
            list(assessment.warnings) if assessment.verdict is CostVerdict.YELLOW else []
        )
        if assessment.verdict is CostVerdict.RED:
            failure = failure_for_class(
                FailureClass.COST_RED,
                _cost_diagnostic(assessment),
                error_code="cost_red",
            )
            last_failure = failure
            attempt = AttemptRecord(
                request_id=resolved_request_id,
                attempt_number=attempt_number,
                prompt_hash=prompt_hash,
                raw_sql=raw_sql,
                validated_sql=validated.sql,
                failure_class=failure.failure_class,
                sanitized_error=failure.sanitized_error,
                guardrail_report=validated.report.to_dict(),
                latency_ms=(time.perf_counter() - attempt_started) * 1000.0,
                sql_fingerprint=sql_fingerprint,
                llm_latency_ms=llm_latency_ms,
                explain_summary=explain_summary_payload,
            )
            attempts.append(attempt)
            audit.record_attempt(attempt)
            decision = ledger.reserve_repair(failure, attempt_number=attempt_number)
            if config.repair and decision.allowed:
                prompt = build_repair_prompts(
                    question,
                    raw_sql,
                    failure.class_name,
                    failure.sanitized_error,
                    context.ddl,
                    attempt_number=attempt_number + 1,
                    max_attempts=max_generation_attempts,
                )
                attempt_number += 1
                continue
            machine.transition(
                RunState.REJECTED_COST,
                attempt_number=attempt_number,
                detail=failure.sanitized_error,
                payload={
                    "failure_class": failure.class_name,
                    "error_code": failure.error_code,
                    "repair_reason": decision.reason.value,
                    "plan_digest": assessment.plan_digest,
                },
            )
            return _finish(
                question=question,
                status=PipelineStatus.REJECTED_COST,
                terminal=RunState.REJECTED_COST,
                machine=machine,
                audit=audit,
                request_id=resolved_request_id,
                config=config,
                max_rows=max_rows,
                timeout=timeout,
                schema_fingerprint=context.schema_fingerprint,
                prompt_hash=initial_prompt_hash,
                model=model,
                base_url_host=base_url_host,
                started=started,
                llm_latency_ms=llm_latency_total,
                execution_latency_ms=None,
                attempts=tuple(attempts),
                response=response,
                execution=None,
                validated=validated,
                guardrail_report=validated.report,
                error=failure.sanitized_error,
                error_code=failure.error_code,
                warnings=(),
                drift_warnings=(),
                metric_bindings=metric_bindings_payload,
                explain_summary=explain_summary_payload,
            )

        machine.transition(
            RunState.EXECUTE,
            attempt_number=attempt_number,
            detail="executing validated SQL",
        )
        execution_started = time.perf_counter()
        try:
            execution = _execute_with_infra_retries(
                executor,
                target_database_url,
                validated,
                max_rows=max_rows,
                statement_timeout=timeout,
                max_attempts=infra_max_attempts,
                base_backoff_seconds=infra_base_backoff_seconds,
                sleep=sleep,
            )
        except ExecutionError as exc:
            execution_latency_ms = (time.perf_counter() - execution_started) * 1000.0
            execution_latency_total += execution_latency_ms
            failure = classify_execution_error(exc)
            last_failure = failure
            attempt = AttemptRecord(
                request_id=resolved_request_id,
                attempt_number=attempt_number,
                prompt_hash=prompt_hash,
                raw_sql=raw_sql,
                validated_sql=validated.sql,
                failure_class=failure.failure_class,
                sanitized_error=failure.sanitized_error,
                guardrail_report=validated.report.to_dict(),
                latency_ms=(time.perf_counter() - attempt_started) * 1000.0,
                sql_fingerprint=sql_fingerprint,
                llm_latency_ms=llm_latency_ms,
                execution_latency_ms=execution_latency_ms,
                explain_summary=explain_summary_payload,
            )
            attempts.append(attempt)
            audit.record_attempt(attempt)

            if failure.failure_class in {FailureClass.DB_ERROR, FailureClass.TIMEOUT}:
                decision = ledger.reserve_repair(failure, attempt_number=attempt_number)
                if config.repair and decision.allowed:
                    prompt = build_repair_prompts(
                        question,
                        raw_sql,
                        failure.class_name,
                        failure.sanitized_error,
                        context.ddl,
                        attempt_number=attempt_number + 1,
                        max_attempts=max_generation_attempts,
                    )
                    attempt_number += 1
                    continue

            machine.transition(
                RunState.FAILED_UNREPAIRABLE,
                attempt_number=attempt_number,
                detail=failure.sanitized_error,
                payload={
                    "failure_class": failure.class_name,
                    "error_code": failure.error_code,
                    "repair_reason": decision.reason.value
                    if "decision" in locals()
                    else "not_repairable",
                },
            )
            return _finish(
                question=question,
                status=PipelineStatus.FAILED,
                terminal=RunState.FAILED_UNREPAIRABLE,
                machine=machine,
                audit=audit,
                request_id=resolved_request_id,
                config=config,
                max_rows=max_rows,
                timeout=timeout,
                schema_fingerprint=context.schema_fingerprint,
                prompt_hash=initial_prompt_hash,
                model=model,
                base_url_host=base_url_host,
                started=started,
                llm_latency_ms=llm_latency_total,
                execution_latency_ms=execution_latency_total,
                attempts=tuple(attempts),
                response=response,
                execution=None,
                validated=validated,
                guardrail_report=validated.report,
                error=failure.sanitized_error,
                error_code=failure.error_code,
                warnings=(),
                drift_warnings=(),
                metric_bindings=metric_bindings_payload,
                explain_summary=explain_summary_payload,
            )

        execution_latency_total += execution.elapsed_ms
        machine.transition(
            RunState.PRESENT,
            attempt_number=attempt_number,
            detail="presenting structured result",
        )
        presentation = presenter_hook(
            execution_presentation_input(
                question=question,
                execution=execution,
                warnings=tuple(cost_warnings),
                guardrail_report=validated.report,
            )
        )
        warnings = list(presentation.warnings)
        if execution.row_count == 0:
            warnings.append("empty_result")
        warnings = _dedupe(warnings)
        terminal = RunState.DONE_WITH_WARNINGS if warnings else RunState.DONE
        attempt = AttemptRecord(
            request_id=resolved_request_id,
            attempt_number=attempt_number,
            prompt_hash=prompt_hash,
            raw_sql=raw_sql,
            validated_sql=validated.sql,
            guardrail_report=validated.report.to_dict(),
            latency_ms=(time.perf_counter() - attempt_started) * 1000.0,
            sql_fingerprint=sql_fingerprint,
            llm_latency_ms=llm_latency_ms,
            execution_latency_ms=execution.elapsed_ms,
            explain_summary=explain_summary_payload,
        )
        attempts.append(attempt)
        audit.record_attempt(attempt)
        machine.transition(
            terminal,
            attempt_number=attempt_number,
            detail="empty result" if warnings else "completed",
            payload={"warnings": warnings},
        )
        return _finish(
            question=question,
            status=PipelineStatus.ANSWERED,
            terminal=terminal,
            machine=machine,
            audit=audit,
            request_id=resolved_request_id,
            config=config,
            max_rows=max_rows,
            timeout=timeout,
            schema_fingerprint=context.schema_fingerprint,
            prompt_hash=initial_prompt_hash,
            model=model,
            base_url_host=base_url_host,
            started=started,
            llm_latency_ms=llm_latency_total,
            execution_latency_ms=execution_latency_total,
            attempts=tuple(attempts),
            response=response,
            execution=execution,
            validated=validated,
            guardrail_report=validated.report,
            error=None,
            error_code=None,
            warnings=tuple(warnings),
            drift_warnings=tuple(drift_warnings),
            explain_summary=explain_summary_payload,
            metric_bindings=metric_bindings_payload,
            summary=presentation.summary,
            grounding=presentation.grounding,
        )


def _machine(
    request_id: str,
    audit: AuditStore,
    event_sink: EventSink | None,
) -> StateMachine:
    def _sink(event: TransitionEvent) -> None:
        audit.record_event(event)
        if event_sink is not None:
            event_sink(event)

    return StateMachine(request_id, sink=_sink)


def _generate_with_infra_retries(
    llm_client: LLMClient,
    prompt: LLMRequest,
    *,
    max_attempts: int,
    base_backoff_seconds: float,
    sleep: Callable[[float], None],
) -> LLMResponse:
    for attempt in range(max_attempts):
        try:
            return llm_client.generate(prompt)
        except LLMConfigurationError:
            raise
        except (LLMRequestError, LLMResponseError):
            if attempt + 1 >= max_attempts:
                raise
            sleep(base_backoff_seconds * (2**attempt))
    raise AssertionError("unreachable")


def _execute_with_infra_retries(
    executor: ExecuteReadOnly,
    target_database_url: str,
    validated: ValidatedSQL,
    *,
    max_rows: int,
    statement_timeout: StatementTimeout,
    max_attempts: int,
    base_backoff_seconds: float,
    sleep: Callable[[float], None],
) -> ExecutionResult:
    for attempt in range(max_attempts):
        try:
            return executor(
                target_database_url,
                validated,
                max_rows=max_rows,
                statement_timeout=statement_timeout,
            )
        except ExecutionError as exc:
            if not exc.transient or attempt + 1 >= max_attempts:
                raise
            sleep(base_backoff_seconds * (2**attempt))
    raise AssertionError("unreachable")


def _guardrail_terminal(failure: Failure) -> RunState:
    if failure.failure_class in {FailureClass.POLICY_HARD, FailureClass.POLICY_SCOPE}:
        return RunState.REJECTED_UNSAFE
    return RunState.FAILED_UNREPAIRABLE


def _config_dict(
    config: PipelineConfig,
    max_generation_attempts: int,
    wall_clock_seconds: float,
) -> dict[str, Any]:
    return {
        "schema_mode": config.schema_mode.value,
        "glossary": config.glossary,
        "repair": config.repair,
        "cost_gate": config.cost_gate,
        "max_generation_attempts": max_generation_attempts,
        "wall_clock_seconds": wall_clock_seconds,
    }


def _finish(
    *,
    question: str,
    status: PipelineStatus,
    terminal: RunState,
    machine: StateMachine,
    audit: AuditStore,
    request_id: str,
    config: PipelineConfig,
    max_rows: int,
    timeout: StatementTimeout,
    schema_fingerprint: str,
    prompt_hash: str,
    model: str,
    base_url_host: str,
    started: float,
    llm_latency_ms: float,
    execution_latency_ms: float | None,
    attempts: tuple[AttemptRecord, ...],
    response: LLMResponse | None,
    execution: ExecutionResult | None,
    validated: ValidatedSQL | None,
    guardrail_report: GuardrailReport | None,
    error: str | None,
    error_code: str | None,
    warnings: tuple[str, ...],
    drift_warnings: tuple[str, ...] = (),
    explain_summary: dict[str, Any] | None = None,
    summary: str | None = None,
    grounding: dict[str, Any] | None = None,
    metric_bindings: dict[str, Any] | None = None,
) -> PipelineResult:
    total_latency_ms = (time.perf_counter() - started) * 1000.0
    security_event = any(event.security_event for event in machine.events)
    # Combine regular warnings with drift warnings
    all_warnings = tuple(warnings) + tuple(drift_warnings)
    final_sql = (
        validated.sql
        if terminal in {RunState.DONE, RunState.DONE_WITH_WARNINGS} and validated is not None
        else response.sql
        if response is not None
        else None
    )
    assumptions = tuple(response.assumptions) if response is not None else ()
    clarification = (
        build_clarification(
            error=error,
            assumptions=assumptions,
            metric_bindings=metric_bindings,
        )
        if terminal is RunState.NEEDS_CLARIFICATION
        else None
    )
    answer_payload = build_answer_payload(
        request_id=request_id,
        question=question,
        status=status.value,
        terminal_state=terminal.value,
        sql=final_sql,
        validated_sql=validated.sql if validated is not None else None,
        tables_used=tuple(response.tables_used) if response is not None else (),
        assumptions=assumptions,
        columns=execution.columns if execution is not None else (),
        rows=execution.rows if execution is not None else (),
        row_count=execution.row_count if execution is not None else 0,
        truncated=execution.truncated if execution is not None else False,
        total_latency_ms=total_latency_ms,
        llm_latency_ms=llm_latency_ms,
        execution_latency_ms=execution_latency_ms,
        warnings=all_warnings,
        error=error,
        error_code=error_code,
        summary=summary,
        grounding=grounding,
        metric_bindings=metric_bindings,
        explain_summary=explain_summary,
        attempts_used=len(attempts),
        config=config,
        clarification=clarification,
    )
    audit.finish_request(
        AuditOutcomeRecord(
            request_id=request_id,
            terminal_state=terminal,
            status=status.value,
            error_code=error_code,
            error_message=error,
            warnings=all_warnings,
            security_event=security_event,
            total_latency_ms=total_latency_ms,
            llm_latency_ms=llm_latency_ms,
            execution_latency_ms=execution_latency_ms,
            row_count=execution.row_count if execution is not None else 0,
            truncated=execution.truncated if execution is not None else False,
            columns=execution.columns if execution is not None else (),
            explain_summary=explain_summary,
            answer_payload=answer_payload,
            completed_at=utcnow(),
        )
    )
    return PipelineResult(
        question=question,
        status=status,
        sql=final_sql,
        tables_used=tuple(response.tables_used) if response is not None else (),
        assumptions=assumptions,
        columns=execution.columns if execution is not None else (),
        rows=execution.rows if execution is not None else (),
        truncated=execution.truncated if execution is not None else False,
        row_count=execution.row_count if execution is not None else 0,
        llm_latency_ms=llm_latency_ms,
        execution_latency_ms=execution_latency_ms,
        total_latency_ms=total_latency_ms,
        schema_fingerprint=schema_fingerprint,
        prompt_hash=prompt_hash,
        model=model,
        base_url_host=base_url_host,
        config=config,
        statement_timeout=timeout.raw,
        max_rows=max_rows,
        validated_sql=validated.sql if validated is not None else None,
        guardrail_report=guardrail_report,
        error=error,
        error_code=error_code,
        request_id=request_id,
        terminal_state=terminal,
        attempts=attempts,
        events=machine.events,
        warnings=all_warnings,
        explain_summary=explain_summary,
        summary=summary,
        grounding=grounding,
        metric_bindings=metric_bindings,
        clarification=clarification,
        answer_payload=answer_payload,
    )


def _cost_diagnostic(assessment: CostAssessment) -> str:
    reason = assessment.reason.strip() or "query plan exceeds the configured cost thresholds"
    hints = [hint for hint in assessment.hints if hint]
    if hints and "Hints:" not in reason:
        reason = f"{reason} | Hints: {' '.join(hints)}"
    return reason


def _explain_summary_dict(assessment: CostAssessment) -> dict[str, Any] | None:
    if assessment.explain_summary is not None:
        return assessment.explain_summary.to_dict()
    payload_summary = assessment.payload.get("explain_summary")
    if isinstance(payload_summary, dict):
        return payload_summary
    return None


def _hash_prompt(system_prompt: str, user_prompt: str) -> str:
    canonical = json.dumps(
        {"system_prompt": system_prompt, "user_prompt": user_prompt},
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _dedupe(values: list[str]) -> list[str]:
    seen: set[str] = set()
    result: list[str] = []
    for value in values:
        if value not in seen:
            seen.add(value)
            result.append(value)
    return result
