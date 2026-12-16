"""Inspect and replay a recorded request without calling the LLM."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from themis_core.executor import ExecutionResult, execute_readonly
from themis_core.guardrails import GuardrailRejection, ValidatedSQL, validate_sql
from themis_core.orchestration.audit import AuditRecord
from themis_core.role_settings import StatementTimeout, load_statement_timeout
from themis_core.schema import (
    SchemaSnapshot,
    introspect_analytics,
    schema_fingerprint,
)


@dataclass(frozen=True, slots=True)
class ReplayResult:
    """Result of revalidating and re-executing a recorded final SQL string."""

    replayed: bool
    reason: str
    columns: tuple[str, ...] = ()
    rows: tuple[tuple[Any, ...], ...] = ()
    truncated: bool = False
    row_count: int = 0
    execution_latency_ms: float | None = None
    schema_fingerprint_matches: bool | None = None
    validated_sql: str | None = None
    error: str | None = None


def replay_record(
    record: AuditRecord,
    *,
    target_database_url: str,
    max_rows: int | None = None,
    statement_timeout: StatementTimeout | str | None = None,
    schema_snapshot: SchemaSnapshot | None = None,
    introspect: Callable[..., SchemaSnapshot] = introspect_analytics,
    execute: Callable[..., ExecutionResult] = execute_readonly,
) -> ReplayResult:
    """Re-run the last recorded validated SQL against the current target schema.

    Replay never calls the LLM and never executes raw model text. If no validated
    SQL was recorded, or the recorded SQL no longer passes the guardrails, the
    request can still be inspected through :class:`AuditRecord` but not replayed.
    """

    replayable = [attempt for attempt in record.attempts if attempt.validated_sql]
    if not replayable:
        return ReplayResult(
            replayed=False,
            reason="no validated SQL was recorded",
        )

    recorded_sql = replayable[-1].validated_sql
    assert recorded_sql is not None
    resolved_max_rows = max_rows if max_rows is not None else record.request.max_rows
    if resolved_max_rows < 1:
        raise ValueError("max_rows must be at least 1")
    timeout = (
        statement_timeout
        if isinstance(statement_timeout, StatementTimeout)
        else load_statement_timeout(statement_timeout)
    )
    snapshot = schema_snapshot or introspect(target_database_url)
    fingerprint_matches = schema_fingerprint(snapshot) == record.request.schema_fingerprint

    try:
        validated: ValidatedSQL = validate_sql(
            recorded_sql,
            snapshot,
            max_rows=resolved_max_rows,
        )
    except GuardrailRejection as exc:
        return ReplayResult(
            replayed=False,
            reason="recorded SQL no longer passes the guardrail policy",
            schema_fingerprint_matches=fingerprint_matches,
            validated_sql=recorded_sql,
            error=exc.message,
        )

    try:
        execution = execute(
            target_database_url,
            validated,
            max_rows=resolved_max_rows,
            statement_timeout=timeout,
        )
    except Exception as exc:
        return ReplayResult(
            replayed=False,
            reason="recorded SQL failed during replay execution",
            schema_fingerprint_matches=fingerprint_matches,
            validated_sql=validated.sql,
            error=str(exc).splitlines()[0][:500],
        )

    return ReplayResult(
        replayed=True,
        reason="replayed recorded validated SQL",
        columns=execution.columns,
        rows=execution.rows,
        truncated=execution.truncated,
        row_count=execution.row_count,
        execution_latency_ms=execution.elapsed_ms,
        schema_fingerprint_matches=fingerprint_matches,
        validated_sql=validated.sql,
    )
