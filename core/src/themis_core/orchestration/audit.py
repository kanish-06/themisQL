"""Append-only audit store and typed request/outcome records."""

from __future__ import annotations

from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Protocol

import psycopg
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from themis_core.orchestration.attempts import AttemptRecord
from themis_core.orchestration.events import TransitionEvent, utcnow
from themis_core.orchestration.failures import FailureClass
from themis_core.orchestration.state_machine import RunState


@dataclass(frozen=True, slots=True)
class AuditRequestRecord:
    """Immutable request metadata written when a request is received."""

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
    created_at: datetime = field(default_factory=utcnow)


@dataclass(frozen=True, slots=True)
class AuditOutcomeRecord:
    """Terminal outcome row; inserted once and never updated."""

    request_id: str
    terminal_state: RunState
    status: str
    error_code: str | None = None
    error_message: str | None = None
    warnings: tuple[str, ...] = ()
    security_event: bool = False
    total_latency_ms: float | None = None
    llm_latency_ms: float | None = None
    execution_latency_ms: float | None = None
    row_count: int | None = None
    truncated: bool = False
    columns: tuple[str, ...] = ()
    explain_summary: dict[str, Any] | None = None
    answer_payload: dict[str, Any] | None = None
    completed_at: datetime = field(default_factory=utcnow)


@dataclass(frozen=True, slots=True)
class AuditRecord:
    """One complete recorded request reconstructed from the append-only store."""

    request: AuditRequestRecord
    events: tuple[TransitionEvent, ...]
    attempts: tuple[AttemptRecord, ...]
    outcome: AuditOutcomeRecord | None
    security_events: tuple[TransitionEvent, ...] = ()


class AuditStore(Protocol):
    """Write/read interface used by the orchestrator, API and replay."""

    def start_request(self, record: AuditRequestRecord) -> None: ...

    def record_event(self, event: TransitionEvent) -> None: ...

    def record_attempt(self, attempt: AttemptRecord) -> None: ...

    def finish_request(self, outcome: AuditOutcomeRecord) -> None: ...

    def get(self, request_id: str) -> AuditRecord | None: ...

    def list_events(self, request_id: str) -> tuple[TransitionEvent, ...]: ...


class NullAuditStore:
    """No-op store for local eval runs and unit tests."""

    def start_request(self, record: AuditRequestRecord) -> None:
        return None

    def record_event(self, event: TransitionEvent) -> None:
        return None

    def record_attempt(self, attempt: AttemptRecord) -> None:
        return None

    def finish_request(self, outcome: AuditOutcomeRecord) -> None:
        return None

    def get(self, request_id: str) -> AuditRecord | None:
        return None

    def list_events(self, request_id: str) -> tuple[TransitionEvent, ...]:
        return ()


class PostgresAuditStore:
    """PostgreSQL implementation of the append-only audit store."""

    def __init__(self, dsn: str) -> None:
        if not dsn.strip():
            raise ValueError("dsn must not be empty")
        self._dsn = dsn

    def start_request(self, record: AuditRequestRecord) -> None:
        with self._connection() as connection, connection.cursor() as cursor:
            cursor.execute(
                """
                INSERT INTO audit.requests (
                    request_id, question, config, schema_mode, schema_fingerprint,
                    prompt_hash, model, base_url_host, statement_timeout, max_rows,
                    created_at
                ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                """,
                (
                    record.request_id,
                    record.question,
                    Jsonb(record.config),
                    record.schema_mode,
                    record.schema_fingerprint,
                    record.prompt_hash,
                    record.model,
                    record.base_url_host,
                    record.statement_timeout,
                    record.max_rows,
                    record.created_at,
                ),
            )

    def record_event(self, event: TransitionEvent) -> None:
        with self._connection() as connection, connection.cursor() as cursor:
            cursor.execute(
                """
                INSERT INTO audit.events (
                    request_id, seq, from_state, to_state, attempt_number, detail,
                    security_event, payload, occurred_at
                ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
                """,
                (
                    event.request_id,
                    event.seq,
                    event.from_state.value if event.from_state is not None else None,
                    event.to_state.value,
                    event.attempt_number,
                    event.detail,
                    event.security_event,
                    Jsonb(event.payload),
                    event.occurred_at,
                ),
            )

    def record_attempt(self, attempt: AttemptRecord) -> None:
        with self._connection() as connection, connection.cursor() as cursor:
            cursor.execute(
                """
                INSERT INTO audit.attempts (
                    request_id, attempt_number, prompt_hash, raw_sql, validated_sql,
                    failure_class, sanitized_error, guardrail_report, latency_ms,
                    prompt_tokens, completion_tokens, sql_fingerprint, security_event,
                    llm_latency_ms, execution_latency_ms, explain_summary, created_at
                ) VALUES (
                    %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s
                )
                """,
                (
                    attempt.request_id,
                    attempt.attempt_number,
                    attempt.prompt_hash,
                    attempt.raw_sql,
                    attempt.validated_sql,
                    attempt.failure_class.value if attempt.failure_class is not None else None,
                    attempt.sanitized_error,
                    Jsonb(attempt.guardrail_report)
                    if attempt.guardrail_report is not None
                    else None,
                    attempt.latency_ms,
                    attempt.prompt_tokens,
                    attempt.completion_tokens,
                    attempt.sql_fingerprint,
                    attempt.security_event,
                    attempt.llm_latency_ms,
                    attempt.execution_latency_ms,
                    Jsonb(attempt.explain_summary) if attempt.explain_summary is not None else None,
                    attempt.created_at,
                ),
            )

    def finish_request(self, outcome: AuditOutcomeRecord) -> None:
        with self._connection() as connection, connection.cursor() as cursor:
            cursor.execute(
                """
                INSERT INTO audit.outcomes (
                    request_id, terminal_state, status, error_code, error_message,
                    warnings, security_event, total_latency_ms, llm_latency_ms,
                    execution_latency_ms, row_count, truncated, columns, explain_summary,
                    answer_payload, completed_at
                ) VALUES (
                    %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s
                )
                """,
                (
                    outcome.request_id,
                    outcome.terminal_state.value,
                    outcome.status,
                    outcome.error_code,
                    outcome.error_message,
                    Jsonb(list(outcome.warnings)),
                    outcome.security_event,
                    outcome.total_latency_ms,
                    outcome.llm_latency_ms,
                    outcome.execution_latency_ms,
                    outcome.row_count,
                    outcome.truncated,
                    Jsonb(list(outcome.columns)),
                    Jsonb(outcome.explain_summary) if outcome.explain_summary is not None else None,
                    Jsonb(outcome.answer_payload) if outcome.answer_payload is not None else None,
                    outcome.completed_at,
                ),
            )

    def get(self, request_id: str) -> AuditRecord | None:
        with self._connection() as connection, connection.cursor() as cursor:
            cursor.execute(
                """
                SELECT request_id::text, question, config, schema_mode,
                       schema_fingerprint, prompt_hash, model, base_url_host,
                       statement_timeout, max_rows, created_at
                FROM audit.requests
                WHERE request_id = %s
                """,
                (request_id,),
            )
            request_row = cursor.fetchone()
            if request_row is None:
                return None

            cursor.execute(
                """
                SELECT request_id::text, seq, from_state, to_state, attempt_number,
                       detail, security_event, payload, occurred_at
                FROM audit.events
                WHERE request_id = %s
                ORDER BY seq
                """,
                (request_id,),
            )
            event_rows = cursor.fetchall()

            cursor.execute(
                """
                SELECT request_id::text, attempt_number, prompt_hash, raw_sql,
                       validated_sql, failure_class, sanitized_error,
                       guardrail_report, latency_ms, prompt_tokens,
                       completion_tokens, sql_fingerprint, security_event,
                       llm_latency_ms, execution_latency_ms, explain_summary, created_at
                FROM audit.attempts
                WHERE request_id = %s
                ORDER BY attempt_number
                """,
                (request_id,),
            )
            attempt_rows = cursor.fetchall()

            cursor.execute(
                """
                SELECT request_id::text, terminal_state, status, error_code,
                       error_message, warnings, security_event, total_latency_ms,
                       llm_latency_ms, execution_latency_ms, row_count, truncated,
                       columns, explain_summary, answer_payload, completed_at
                FROM audit.outcomes
                WHERE request_id = %s
                """,
                (request_id,),
            )
            outcome_row = cursor.fetchone()

        request = _request_from_row(request_row)
        events = tuple(_event_from_row(row) for row in event_rows)
        attempts = tuple(_attempt_from_row(row) for row in attempt_rows)
        outcome = _outcome_from_row(outcome_row) if outcome_row is not None else None
        return AuditRecord(
            request=request,
            events=events,
            attempts=attempts,
            outcome=outcome,
            security_events=tuple(event for event in events if event.security_event),
        )

    def list_events(self, request_id: str) -> tuple[TransitionEvent, ...]:
        with self._connection() as connection, connection.cursor() as cursor:
            cursor.execute(
                """
                SELECT request_id::text, seq, from_state, to_state, attempt_number,
                       detail, security_event, payload, occurred_at
                FROM audit.events
                WHERE request_id = %s
                ORDER BY seq
                """,
                (request_id,),
            )
            rows = cursor.fetchall()
        return tuple(_event_from_row(row) for row in rows)

    @contextmanager
    def _connection(self) -> Any:
        connection = psycopg.connect(
            self._dsn,
            autocommit=True,
            row_factory=dict_row,
        )
        try:
            yield connection
        finally:
            connection.close()


def _request_from_row(row: dict[str, Any]) -> AuditRequestRecord:
    return AuditRequestRecord(
        request_id=str(row["request_id"]),
        question=str(row["question"]),
        config=dict(row["config"]),
        schema_mode=str(row["schema_mode"]),
        schema_fingerprint=str(row["schema_fingerprint"]),
        prompt_hash=str(row["prompt_hash"]),
        model=str(row["model"]),
        base_url_host=str(row["base_url_host"]),
        statement_timeout=str(row["statement_timeout"]),
        max_rows=int(row["max_rows"]),
        created_at=row["created_at"],
    )


def _event_from_row(row: dict[str, Any]) -> TransitionEvent:
    from_state = row["from_state"]
    return TransitionEvent(
        request_id=str(row["request_id"]),
        seq=int(row["seq"]),
        from_state=RunState(from_state) if from_state is not None else None,
        to_state=RunState(str(row["to_state"])),
        occurred_at=row["occurred_at"],
        attempt_number=row["attempt_number"],
        detail=str(row["detail"]),
        security_event=bool(row["security_event"]),
        payload=dict(row["payload"]),
    )


def _attempt_from_row(row: dict[str, Any]) -> AttemptRecord:
    failure = row["failure_class"]
    return AttemptRecord(
        request_id=str(row["request_id"]),
        attempt_number=int(row["attempt_number"]),
        prompt_hash=str(row["prompt_hash"]),
        raw_sql=row["raw_sql"],
        validated_sql=row["validated_sql"],
        failure_class=FailureClass(str(failure)) if failure is not None else None,
        sanitized_error=row["sanitized_error"],
        guardrail_report=row["guardrail_report"],
        latency_ms=row["latency_ms"],
        prompt_tokens=row["prompt_tokens"],
        completion_tokens=row["completion_tokens"],
        sql_fingerprint=row["sql_fingerprint"],
        security_event=bool(row["security_event"]),
        llm_latency_ms=row["llm_latency_ms"],
        execution_latency_ms=row["execution_latency_ms"],
        explain_summary=row["explain_summary"],
        created_at=row["created_at"],
    )


def _outcome_from_row(row: dict[str, Any]) -> AuditOutcomeRecord:
    return AuditOutcomeRecord(
        request_id=str(row["request_id"]),
        terminal_state=RunState(str(row["terminal_state"])),
        status=str(row["status"]),
        error_code=row["error_code"],
        error_message=row["error_message"],
        warnings=tuple(str(item) for item in row["warnings"]),
        security_event=bool(row["security_event"]),
        total_latency_ms=row["total_latency_ms"],
        llm_latency_ms=row["llm_latency_ms"],
        execution_latency_ms=row["execution_latency_ms"],
        row_count=row["row_count"],
        truncated=bool(row["truncated"]),
        columns=tuple(str(item) for item in row["columns"]),
        explain_summary=row["explain_summary"],
        answer_payload=row.get("answer_payload"),
        completed_at=row["completed_at"],
    )
