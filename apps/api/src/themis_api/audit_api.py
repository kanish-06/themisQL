"""Audit inspection and replay endpoints for the themisQL API."""

from __future__ import annotations

from collections.abc import AsyncGenerator, Callable
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, ConfigDict, Field
from themis_core.orchestration.attempts import AttemptRecord
from themis_core.orchestration.audit import (
    AuditOutcomeRecord,
    AuditRecord,
    AuditRequestRecord,
    AuditStore,
    PostgresAuditStore,
)
from themis_core.orchestration.events import TransitionEvent
from themis_core.orchestration.replay import replay_record
from themis_core.orchestration.state_machine import RunState
from themis_core.pipeline import C0Runner
from themis_core.role_settings import StatementTimeout, load_statement_timeout
from themis_core.schema import introspect_analytics
from themis_llm import LLMClient

from .ask import AskRequest
from .config import Settings, get_settings
from .events import EventBroker, stream_persisted_events

router = APIRouter(prefix="/audit", tags=["audit"])


# ---------- Response models ----------


class AttemptResponse(BaseModel):
    """One generation attempt from the audit log."""

    model_config = ConfigDict(from_attributes=True)

    attempt_number: int
    prompt_hash: str
    raw_sql: str | None
    validated_sql: str | None
    failure_class: str | None
    sanitized_error: str | None
    guardrail_report: dict[str, Any] | None
    latency_ms: float | None
    prompt_tokens: int | None
    completion_tokens: int | None
    sql_fingerprint: str | None
    security_event: bool
    llm_latency_ms: float | None
    execution_latency_ms: float | None
    created_at: str


class EventResponse(BaseModel):
    """One state machine transition event from the audit log."""

    model_config = ConfigDict(from_attributes=True)

    seq: int
    from_state: str | None
    to_state: str
    attempt_number: int | None
    detail: str
    security_event: bool
    payload: dict[str, Any]
    occurred_at: str


class AuditRequestResponse(BaseModel):
    """Request metadata from the audit log."""

    model_config = ConfigDict(from_attributes=True)

    request_id: str
    question: str
    config: dict[str, Any]
    schema_mode: str
    schema_fingerprint: str
    prompt_hash: str
    model: str
    base_url_host: str
    statement_timeout: str
    max_rows: int
    created_at: str


class AuditOutcomeResponse(BaseModel):
    """Terminal outcome from the audit log."""

    model_config = ConfigDict(from_attributes=True)

    request_id: str
    terminal_state: str
    status: str
    error_code: str | None
    error_message: str | None
    warnings: list[str]
    security_event: bool
    total_latency_ms: float | None
    llm_latency_ms: float | None
    execution_latency_ms: float | None
    row_count: int | None
    truncated: bool
    columns: list[str]
    completed_at: str


class AuditRecordResponse(BaseModel):
    """Complete reconstructed audit record."""

    model_config = ConfigDict(from_attributes=True)

    request: AuditRequestResponse
    events: list[EventResponse]
    attempts: list[AttemptResponse]
    outcome: AuditOutcomeResponse | None
    security_events: list[EventResponse]


class ReplayRequest(BaseModel):
    """Request body for audit replay."""

    model_config = ConfigDict(extra="forbid")

    max_rows: int | None = Field(default=None, ge=1, le=10_000)
    statement_timeout: str | None = None


class ReplayResponse(BaseModel):
    """Response from audit replay."""

    model_config = ConfigDict(from_attributes=True)

    replayed: bool
    reason: str
    columns: list[str] = Field(default_factory=list)
    rows: list[list[Any]] = Field(default_factory=list)
    truncated: bool = False
    row_count: int = 0
    execution_latency_ms: float | None = None
    schema_fingerprint_matches: bool | None = None
    validated_sql: str | None = None
    error: str | None = None


# ---------- Dependency ----------


def get_audit_store(settings: Annotated[Settings, Depends(get_settings)]) -> AuditStore:
    """Get the Postgres audit store for the configured app database."""
    return PostgresAuditStore(settings.app_database_url.get_secret_value())


def _to_attempt_response(attempt: AttemptRecord) -> AttemptResponse:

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
        created_at=attempt.created_at.isoformat() if attempt.created_at else "",
    )


def _to_event_response(event: TransitionEvent) -> EventResponse:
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


def _to_request_response(request: AuditRequestRecord) -> AuditRequestResponse:
    return AuditRequestResponse(
        request_id=request.request_id,
        question=request.question,
        config=request.config,
        schema_mode=request.schema_mode,
        schema_fingerprint=request.schema_fingerprint,
        prompt_hash=request.prompt_hash,
        model=request.model,
        base_url_host=request.base_url_host,
        statement_timeout=request.statement_timeout,
        max_rows=request.max_rows,
        created_at=request.created_at.isoformat() if request.created_at else "",
    )


def _to_outcome_response(outcome: AuditOutcomeRecord) -> AuditOutcomeResponse:
    return AuditOutcomeResponse(
        request_id=outcome.request_id,
        terminal_state=outcome.terminal_state.value,
        status=outcome.status,
        error_code=outcome.error_code,
        error_message=outcome.error_message,
        warnings=list(outcome.warnings),
        security_event=outcome.security_event,
        total_latency_ms=outcome.total_latency_ms,
        llm_latency_ms=outcome.llm_latency_ms,
        execution_latency_ms=outcome.execution_latency_ms,
        row_count=outcome.row_count,
        truncated=outcome.truncated,
        columns=list(outcome.columns),
        completed_at=outcome.completed_at.isoformat() if outcome.completed_at else "",
    )


# ---------- Endpoints ----------


@router.get("/{request_id}", response_model=AuditRecordResponse)
async def get_audit_record(
    request_id: str,
    audit_store: Annotated[AuditStore, Depends(get_audit_store)],
) -> AuditRecordResponse:
    """Retrieve a complete audit record by request ID."""
    record = audit_store.get(request_id)
    if record is None:
        raise HTTPException(status_code=404, detail="Audit record not found")

    return AuditRecordResponse(
        request=_to_request_response(record.request),
        events=[_to_event_response(e) for e in record.events],
        attempts=[_to_attempt_response(a) for a in record.attempts],
        outcome=_to_outcome_response(record.outcome) if record.outcome else None,
        security_events=[_to_event_response(e) for e in record.security_events],
    )


@router.post("/{request_id}/replay", response_model=ReplayResponse)
async def replay_audit_record(
    request_id: str,
    payload: ReplayRequest,
    settings: Annotated[Settings, Depends(get_settings)],
    audit_store: Annotated[AuditStore, Depends(get_audit_store)],
) -> ReplayResponse:
    """Revalidate and re-execute the last recorded validated SQL without calling the LLM.

    This re-runs the guardrail validation and executor against the current target
    schema, reporting any schema-fingerprint drift.
    """
    record = audit_store.get(request_id)
    if record is None:
        raise HTTPException(status_code=404, detail="Audit record not found")

    if record.outcome is None:
        raise HTTPException(
            status_code=409,
            detail="Request has no terminal outcome; cannot replay",
        )

    target_database_url = settings.target_database_url.get_secret_value()
    max_rows = payload.max_rows or settings.ask_max_rows
    statement_timeout = (
        StatementTimeout(raw=payload.statement_timeout, seconds=0)
        if payload.statement_timeout
        else load_statement_timeout()
    )

    # Get the current schema snapshot for fingerprint comparison
    current_snapshot = introspect_analytics(target_database_url)

    result = replay_record(
        record=AuditRecord(
            request=record.request,
            events=record.events,
            attempts=record.attempts,
            outcome=record.outcome,
            security_events=record.security_events,
        ),
        target_database_url=target_database_url,
        max_rows=max_rows,
        statement_timeout=statement_timeout,
        schema_snapshot=current_snapshot,
    )

    return ReplayResponse(
        replayed=result.replayed,
        reason=result.reason,
        columns=list(result.columns),
        rows=[list(row) for row in result.rows],
        truncated=result.truncated,
        row_count=result.row_count,
        execution_latency_ms=result.execution_latency_ms,
        schema_fingerprint_matches=result.schema_fingerprint_matches,
        validated_sql=result.validated_sql,
        error=result.error,
    )


# ---------- Ask events (SSE) ----------


class AskEventsRouter:
    """Router for the /ask/{request_id}/events SSE endpoint."""

    def __init__(self, audit_store_dependency: Callable[..., AuditStore]):
        self._audit_store_dependency = audit_store_dependency
        self._router = APIRouter(prefix="/ask", tags=["ask"])

        @self._router.get("/{request_id}/events")
        async def get_ask_events(
            request_id: str,
            audit_store: Annotated[AuditStore, Depends(audit_store_dependency)],
            after_seq: int = Query(0, ge=0, description="Only return events with seq > after_seq"),
        ) -> StreamingResponse:
            """SSE stream that replays persisted events then tails live events."""

            async def event_generator() -> AsyncGenerator[str, None]:
                async for frame in stream_persisted_events(
                    audit_store, request_id, after_seq=after_seq
                ):
                    yield frame

            return StreamingResponse(
                event_generator(),
                media_type="text/event-stream",
                headers={
                    "Cache-Control": "no-cache",
                    "Connection": "keep-alive",
                    "X-Accel-Buffering": "no",
                },
            )

    @property
    def router(self) -> APIRouter:
        return self._router


# ---------- Ask stream (SSE execution) ----------


class AskStreamRouter:
    """Router for the POST /ask/stream SSE endpoint."""

    def __init__(
        self,
        ask_runner_dependency: Callable[..., Any],
        audit_store_dependency: Callable[..., AuditStore],
        llm_client_dependency: Callable[..., LLMClient],
    ):
        self._ask_runner_dependency = ask_runner_dependency
        self._audit_store_dependency = audit_store_dependency
        self._llm_client_dependency = llm_client_dependency
        self._router = APIRouter(prefix="/ask", tags=["ask"])

        @self._router.post("/stream")
        async def ask_stream(
            payload: AskRequest,
            settings: Annotated[Settings, Depends(get_settings)],
            audit_store: Annotated[AuditStore, Depends(audit_store_dependency)],
            llm_client: Annotated[LLMClient, Depends(llm_client_dependency)],
            runner: Annotated[C0Runner, Depends(ask_runner_dependency)],
        ) -> StreamingResponse:
            """SSE streaming execution of a question."""
            from uuid import uuid4

            from .ask import AskError, run_ask
            from .events import stream_execution

            request_id = str(uuid4())
            broker = EventBroker()

            def run() -> None:
                try:
                    result = run_ask(
                        payload.question,
                        target_database_url=settings.target_database_url.get_secret_value(),
                        max_rows=settings.ask_max_rows,
                        llm_client=llm_client,
                        runner=runner,
                        request_id=request_id,
                        audit_store=audit_store,
                        event_sink=broker.publish,
                        repair=settings.ask_repair_enabled,
                        repair_wall_clock_seconds=settings.ask_repair_wall_clock_seconds,
                    )
                    # Convert to response dict for SSE
                    broker.publish_result(
                        {
                            "request_id": result.request_id,
                            "terminal_state": result.terminal_state,
                            "status": result.status,
                            "sql": result.sql,
                            "tables_used": result.tables_used,
                            "assumptions": result.assumptions,
                            "columns": result.columns,
                            "rows": result.rows,
                            "row_count": result.row_count,
                            "truncated": result.truncated,
                            "latency_ms": result.latency_ms,
                            "llm_latency_ms": result.llm_latency_ms,
                            "execution_latency_ms": result.execution_latency_ms,
                            "warnings": result.warnings,
                            "error": result.error,
                            "error_code": result.error_code,
                        }
                    )
                    broker.finish(
                        RunState(result.terminal_state)
                        if result.terminal_state
                        else RunState.FAILED_UNREPAIRABLE
                    )
                except AskError as exc:
                    broker.publish_error(exc.code, exc.message)
                except Exception as exc:
                    broker.publish_error("internal_error", str(exc))

            async def event_generator() -> AsyncGenerator[str, None]:
                async for frame in stream_execution(broker, run):
                    yield frame

            return StreamingResponse(
                event_generator(),
                media_type="text/event-stream",
                headers={
                    "Cache-Control": "no-cache",
                    "Connection": "keep-alive",
                    "X-Accel-Buffering": "no",
                },
            )

    @property
    def router(self) -> APIRouter:
        return self._router
