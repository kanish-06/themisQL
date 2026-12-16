"""Typed response serialization shared by ask, replay and audit endpoints.

Every endpoint that returns an answer (``POST /ask``, the terminal SSE result,
``GET /ask/{id}`` and replay responses) is built from the same typed Pydantic
contracts so the Next.js frontend sees one stable payload shape.
"""

from __future__ import annotations

from typing import Any

from themis_core.orchestration.attempts import AttemptRecord
from themis_core.orchestration.audit import AuditRecord
from themis_core.orchestration.events import TransitionEvent
from themis_core.pipeline import PipelineResult
from themis_core.presenter import config_label, config_label_from_dict, jsonable_rows

from .ask import (
    AskResponse,
    AttemptResponse,
    ClarificationResponse,
    EventResponse,
    GroundingResponse,
    MetricBindingsResponse,
    Provenance,
)


def serialize_pipeline_result(result: PipelineResult) -> AskResponse:
    """Convert one live pipeline result into the stable public ask contract."""

    attempts = [_attempt_to_response(attempt) for attempt in result.attempts]
    events = [_event_to_response(event) for event in result.events]
    request_id = result.request_id or None
    provenance = Provenance(
        config=config_label(result.config),
        schema_mode=result.config.schema_mode.value,
        schema_fingerprint=result.schema_fingerprint,
        prompt_hash=result.prompt_hash,
        model=result.model,
        base_url_host=result.base_url_host,
        statement_timeout=result.statement_timeout,
        max_rows=result.max_rows,
        validated_sql=result.validated_sql,
        tables_used=list(result.tables_used),
        metric_bindings=_metric_bindings(result.metric_bindings),
        assumptions=list(result.assumptions),
        warnings=list(result.warnings),
        explain_summary=result.explain_summary,
        attempts_used=len(result.attempts),
        audit_id=request_id,
        replay_endpoint=f"/ask/{request_id}/replay" if request_id else None,
        guardrail_report=(
            result.guardrail_report.to_dict() if result.guardrail_report is not None else None
        ),
    )
    return AskResponse(
        status=result.status,
        question=result.question,
        sql=result.sql,
        tables_used=list(result.tables_used),
        assumptions=list(result.assumptions),
        columns=list(result.columns),
        rows=jsonable_rows(result.rows),
        row_count=result.row_count,
        truncated=result.truncated,
        latency_ms=result.total_latency_ms,
        llm_latency_ms=result.llm_latency_ms,
        execution_latency_ms=result.execution_latency_ms,
        error=result.error,
        error_code=result.error_code,
        summary=result.summary,
        grounding=_grounding(result.grounding),
        clarification=_clarification(result.clarification),
        provenance=provenance,
        request_id=request_id,
        terminal_state=result.terminal_state.value if result.terminal_state else None,
        attempts=attempts,
        events=events,
        warnings=list(result.warnings),
    )


def audit_record_to_ask_response(record: AuditRecord) -> AskResponse:
    """Reconstruct the typed ask response for ``GET /ask/{id}``.

    New rows carry the persisted ``answer_payload`` snapshot. Legacy rows with
    ``answer_payload IS NULL`` are still readable: columns, warnings, errors,
    SQL, provenance and attempts are reconstructed from the audit tables and the
    result rows are returned as an empty collection.
    """

    request = record.request
    outcome = record.outcome
    payload: dict[str, Any] = {}
    if outcome is not None and isinstance(outcome.answer_payload, dict):
        payload = dict(outcome.answer_payload)

    columns = _string_list(payload.get("columns"))
    if not columns and outcome is not None:
        columns = list(outcome.columns)
    rows = _row_list(payload.get("rows"))
    row_count = _int_or(
        payload.get("row_count"),
        outcome.row_count if outcome is not None and outcome.row_count is not None else len(rows),
    )
    truncated = bool(payload.get("truncated", outcome.truncated if outcome is not None else False))
    warnings = _string_list(payload.get("warnings"))
    if "warnings" not in payload and outcome is not None:
        warnings = list(outcome.warnings)
    tables_used = _string_list(payload.get("tables_used"))
    assumptions = _string_list(payload.get("assumptions"))
    metric_bindings = _metric_bindings(payload.get("metric_bindings"))
    summary = payload.get("summary") if isinstance(payload.get("summary"), str) else None
    grounding = _grounding(payload.get("grounding"))
    clarification = _clarification(payload.get("clarification"))

    validated_sql = _optional_str(payload.get("validated_sql"))
    if validated_sql is None:
        validated_sql = _latest_attempt_value(record.attempts, "validated_sql")
    sql = _optional_str(payload.get("sql"))
    if sql is None:
        sql = validated_sql or _latest_attempt_value(record.attempts, "raw_sql")

    explain_summary = payload.get("explain_summary")
    if not isinstance(explain_summary, dict):
        explain_summary = outcome.explain_summary if outcome is not None else None

    status = payload.get("status")
    if not isinstance(status, str):
        status = outcome.status if outcome is not None else "pending"
    terminal_state = payload.get("terminal_state")
    if not isinstance(terminal_state, str):
        terminal_state = outcome.terminal_state.value if outcome is not None else None
    error = payload.get("error")
    if not isinstance(error, str):
        error = outcome.error_message if outcome is not None else None
    error_code = payload.get("error_code")
    if not isinstance(error_code, str):
        error_code = outcome.error_code if outcome is not None else None

    total_latency_ms = _float_or(
        payload.get("latency_ms"),
        outcome.total_latency_ms if outcome is not None else None,
    )
    llm_latency_ms = _float_or(
        payload.get("llm_latency_ms"),
        outcome.llm_latency_ms if outcome is not None else None,
    )
    execution_latency_ms = _float_or(
        payload.get("execution_latency_ms"),
        outcome.execution_latency_ms if outcome is not None else None,
    )

    config_label_value = payload.get("config_label")
    if not isinstance(config_label_value, str) or not config_label_value:
        config_label_value = config_label_from_dict(request.config)

    guardrail_report = payload.get("guardrail_report")
    if not isinstance(guardrail_report, dict):
        guardrail_report = _latest_guardrail_report(record.attempts)

    attempts_used = _int_or(payload.get("attempts_used"), len(record.attempts))
    provenance = Provenance(
        config=config_label_value,
        schema_mode=request.schema_mode,
        schema_fingerprint=request.schema_fingerprint,
        prompt_hash=request.prompt_hash,
        model=request.model,
        base_url_host=request.base_url_host,
        statement_timeout=request.statement_timeout,
        max_rows=request.max_rows,
        validated_sql=validated_sql,
        tables_used=tables_used,
        metric_bindings=metric_bindings,
        assumptions=assumptions,
        warnings=warnings,
        explain_summary=explain_summary,
        attempts_used=attempts_used,
        audit_id=request.request_id,
        replay_endpoint=f"/ask/{request.request_id}/replay",
        guardrail_report=guardrail_report,
    )

    return AskResponse(
        status=status,
        question=request.question,
        sql=sql,
        tables_used=tables_used,
        assumptions=assumptions,
        columns=columns,
        rows=rows,
        row_count=row_count,
        truncated=truncated,
        latency_ms=total_latency_ms,
        llm_latency_ms=llm_latency_ms,
        execution_latency_ms=execution_latency_ms,
        error=error,
        error_code=error_code,
        summary=summary,
        grounding=grounding,
        clarification=clarification,
        provenance=provenance,
        request_id=request.request_id,
        terminal_state=terminal_state,
        attempts=[_attempt_to_response(attempt) for attempt in record.attempts],
        events=[_event_to_response(event) for event in record.events],
        warnings=warnings,
    )


def _attempt_to_response(attempt: AttemptRecord) -> AttemptResponse:
    return AttemptResponse(
        attempt_number=attempt.attempt_number,
        prompt_hash=attempt.prompt_hash,
        raw_sql=attempt.raw_sql,
        validated_sql=attempt.validated_sql,
        failure_class=attempt.failure_class.value if attempt.failure_class else None,
        sanitized_error=attempt.sanitized_error,
        guardrail_report=attempt.guardrail_report,
        latency_ms=attempt.latency_ms,
        prompt_tokens=attempt.prompt_tokens,
        completion_tokens=attempt.completion_tokens,
        sql_fingerprint=attempt.sql_fingerprint,
        security_event=attempt.security_event,
        llm_latency_ms=attempt.llm_latency_ms,
        execution_latency_ms=attempt.execution_latency_ms,
    )


def _event_to_response(event: TransitionEvent) -> EventResponse:
    return EventResponse(
        seq=event.seq,
        from_state=event.from_state.value if event.from_state else None,
        to_state=event.to_state.value,
        attempt_number=event.attempt_number,
        detail=event.detail,
        security_event=event.security_event,
        payload=event.payload,
        occurred_at=event.occurred_at.isoformat(),
    )


def _grounding(value: Any) -> GroundingResponse | None:
    if not isinstance(value, dict):
        return None
    return GroundingResponse.model_validate(value)


def _clarification(value: Any) -> ClarificationResponse | None:
    if not isinstance(value, dict):
        return None
    return ClarificationResponse.model_validate(value)


def _metric_bindings(value: Any) -> MetricBindingsResponse | None:
    if not isinstance(value, dict):
        return None
    return MetricBindingsResponse.model_validate(value)


def _string_list(value: Any) -> list[str]:
    if not isinstance(value, list):
        return []
    return [str(item) for item in value]


def _row_list(value: Any) -> list[list[Any]]:
    if not isinstance(value, list):
        return []
    return [list(row) if isinstance(row, (list, tuple)) else [row] for row in value]


def _optional_str(value: Any) -> str | None:
    return value if isinstance(value, str) else None


def _int_or(value: Any, fallback: int) -> int:
    if isinstance(value, bool):
        return fallback
    if isinstance(value, int):
        return value
    return fallback


def _float_or(value: Any, fallback: float | None) -> float | None:
    if isinstance(value, bool):
        return fallback
    if isinstance(value, (int, float)):
        return float(value)
    return fallback


def _latest_attempt_value(attempts: tuple[AttemptRecord, ...], attribute: str) -> str | None:
    for attempt in reversed(attempts):
        value = getattr(attempt, attribute)
        if isinstance(value, str) and value:
            return value
    return None


def _latest_guardrail_report(attempts: tuple[AttemptRecord, ...]) -> dict[str, Any] | None:
    for attempt in reversed(attempts):
        if isinstance(attempt.guardrail_report, dict):
            return attempt.guardrail_report
    return None
