"""``POST /ask`` request/response models and the C0 endpoint pipeline.

Generated SQL passes through the pure AST guardrail engine before execution;
only the AST-serialized, LIMIT-rewritten SQL reaches the read-only executor.
"""

from __future__ import annotations

import datetime as dt
from collections.abc import Callable
from decimal import Decimal
from functools import lru_cache
from typing import Any
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field, field_validator
from themis_core.executor import ExecutionError
from themis_core.guardrails import GuardrailRejection
from themis_core.orchestration.audit import AuditStore
from themis_core.orchestration.events import EventSink
from themis_core.pipeline import PipelineResult, PipelineStatus, run_c0, run_pipeline
from themis_core.schema import SchemaIntrospectionError
from themis_llm import (
    LLMClient,
    LLMConfigurationError,
    LLMHTTPError,
    LLMResponseError,
    OpenAICompatibleLLMClient,
)

C0Runner = Callable[..., PipelineResult]
EXECUTOR_SAFETY = "ast_guardrail_validated_readonly"
ROW_ENCODING = "decimal_as_string_dates_iso8601"


class AskRequest(BaseModel):
    """One natural-language analytics question."""

    model_config = ConfigDict(extra="forbid")

    question: str = Field(min_length=1, max_length=4000)

    @field_validator("question")
    @classmethod
    def _question_must_not_be_blank(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("question must not be blank")
        return stripped


class AttemptResponse(BaseModel):
    """One generation attempt included in the ask response."""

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


class EventResponse(BaseModel):
    """One state machine transition event included in the ask response."""

    model_config = ConfigDict(from_attributes=True)

    seq: int
    from_state: str | None
    to_state: str
    attempt_number: int | None
    detail: str
    security_event: bool
    payload: dict[str, Any]
    occurred_at: str


class Provenance(BaseModel):
    """Deterministic metadata shown with every answer."""

    config: str
    schema_mode: str
    schema_fingerprint: str
    prompt_hash: str
    model: str
    base_url_host: str
    statement_timeout: str
    max_rows: int
    guardrail_report: dict[str, Any] | None = None
    row_encoding: str = ROW_ENCODING
    executor_safety: str = EXECUTOR_SAFETY


class AskResponse(BaseModel):
    """Structured ``/ask`` result including SQL, rows, provenance, and full lifecycle."""

    status: PipelineStatus | str
    question: str
    sql: str | None = None
    tables_used: list[str] = Field(default_factory=list)
    assumptions: list[str] = Field(default_factory=list)
    columns: list[str] = Field(default_factory=list)
    rows: list[list[Any]] = Field(default_factory=list)
    row_count: int = 0
    truncated: bool = False
    latency_ms: float | None = None
    llm_latency_ms: float | None = None
    execution_latency_ms: float | None = None
    error: str | None = None
    error_code: str | None = None
    provenance: Provenance | None = None
    request_id: str | None = None
    terminal_state: str | None = None
    attempts: list[AttemptResponse] = Field(default_factory=list)
    events: list[EventResponse] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)


class AskError(RuntimeError):
    """A mapped pipeline failure with an HTTP status and stable error code."""

    def __init__(self, message: str, *, http_status: int, code: str) -> None:
        super().__init__(message)
        self.message = message
        self.http_status = http_status
        self.code = code


@lru_cache(maxsize=1)
def get_llm_client() -> LLMClient:
    """Construct the configured LLM client lazily (keeps ``/healthz`` offline)."""

    return OpenAICompatibleLLMClient()


def get_c0_runner() -> C0Runner:
    """Return the production C0 runner; tests override this dependency."""

    return run_c0


def get_pipeline_runner() -> C0Runner:
    """Return the production M3 pipeline runner; tests override this dependency."""

    return run_pipeline


def run_ask(
    question: str,
    *,
    target_database_url: str,
    max_rows: int,
    llm_client: LLMClient,
    runner: C0Runner | None = None,
    config: Any = None,
    request_id: str | None = None,
    audit_store: AuditStore | None = None,
    event_sink: EventSink | None = None,
    repair: bool = False,
    repair_wall_clock_seconds: float = 60.0,
    app_database_url: str | None = None,
) -> AskResponse:
    """Run the pipeline and map failures to a stable ``AskError``."""

    resolved_request_id = request_id or str(uuid4())

    try:
        if config is None:
            from themis_core.config import C0_CONFIG, C0_REPAIR_CONFIG

            config = C0_REPAIR_CONFIG if repair else C0_CONFIG

        c0 = runner if runner is not None else run_pipeline

        # Configure drift check for PRUNED mode
        from themis_core.pipeline import DriftCheckConfig

        drift_check = None
        if config.schema_mode.value == "pruned" and app_database_url:
            drift_check = DriftCheckConfig(
                app_database_url=app_database_url,
                check_at_startup=False,  # Done at API startup
                check_pre_execution=True,
                fail_on_drift=False,  # Warn only, don't fail
            )

        result = c0(
            question,
            target_database_url=target_database_url,
            llm_client=llm_client,
            max_rows=max_rows,
            config=config,
            request_id=resolved_request_id,
            audit_store=audit_store,
            event_sink=event_sink,
            wall_clock_seconds=repair_wall_clock_seconds,
            drift_check=drift_check,
        )
    except LLMConfigurationError as exc:
        raise AskError(
            "LLM is not configured; set LLM_BASE_URL, LLM_API_KEY and LLM_MODEL.",
            http_status=503,
            code="llm_not_configured",
        ) from exc
    except LLMHTTPError as exc:
        raise AskError(
            f"LLM provider request failed (HTTP {exc.status_code}).",
            http_status=502,
            code="llm_http_error",
        ) from exc
    except LLMResponseError as exc:
        raise AskError(
            "LLM output did not match the required SQL schema.",
            http_status=502,
            code="llm_invalid_output",
        ) from exc
    except SchemaIntrospectionError as exc:
        raise AskError(
            "Could not introspect the analytics schema.",
            http_status=503,
            code="schema_unavailable",
        ) from exc
    except GuardrailRejection as exc:
        raise AskError(
            f"SQL rejected by guardrail policy: {exc.message}",
            http_status=400,
            code=exc.code.value,
        ) from exc
    except ExecutionError as exc:
        if exc.timed_out:
            raise AskError(
                "The query exceeded the statement timeout.",
                http_status=504,
                code="statement_timeout",
            ) from exc
        raise AskError(
            f"SQL execution failed: {exc}",
            http_status=400,
            code="execution_error",
        ) from exc

    return _to_response(result)


def _to_response(result: PipelineResult) -> AskResponse:
    rows = [[_jsonable_cell(value) for value in row] for row in result.rows]

    # Determine config string for provenance
    is_c0 = (
        result.config.schema_mode.value == "full_ddl"
        and not result.config.glossary
        and not result.config.cost_gate
    )
    if result.config.repair:
        config_str = "c0_repair"
    elif is_c0:
        config_str = "c0"
    else:
        config_str = f"{result.config.schema_mode.value}"

    provenance = Provenance(
        config=config_str,
        schema_mode=result.config.schema_mode.value,
        schema_fingerprint=result.schema_fingerprint,
        prompt_hash=result.prompt_hash,
        model=result.model,
        base_url_host=result.base_url_host,
        statement_timeout=result.statement_timeout,
        max_rows=result.max_rows,
        guardrail_report=(
            result.guardrail_report.to_dict() if result.guardrail_report is not None else None
        ),
    )

    attempts_resp = []
    for attempt in result.attempts:
        attempts_resp.append(
            AttemptResponse(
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
        )

    events_resp = []
    for event in result.events:
        events_resp.append(
            EventResponse(
                seq=event.seq,
                from_state=event.from_state.value if event.from_state else None,
                to_state=event.to_state.value,
                attempt_number=event.attempt_number,
                detail=event.detail,
                security_event=event.security_event,
                payload=event.payload,
                occurred_at=event.occurred_at.isoformat(),
            )
        )

    return AskResponse(
        status=result.status,
        question=result.question,
        sql=result.sql,
        tables_used=list(result.tables_used),
        assumptions=list(result.assumptions),
        columns=list(result.columns),
        rows=rows,
        row_count=result.row_count,
        truncated=result.truncated,
        latency_ms=result.total_latency_ms,
        llm_latency_ms=result.llm_latency_ms,
        execution_latency_ms=result.execution_latency_ms,
        error=result.error,
        error_code=result.error_code,
        provenance=provenance,
        request_id=result.request_id,
        terminal_state=result.terminal_state.value if result.terminal_state else None,
        attempts=attempts_resp,
        events=events_resp,
        warnings=list(result.warnings),
    )


def _jsonable_cell(value: Any) -> Any:
    """Preserve exact numerics and stable timestamp/date encodings in JSON."""

    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, (dt.datetime, dt.date, dt.time)):
        return value.isoformat()
    if isinstance(value, (bytes, bytearray, memoryview)):
        return bytes(value).hex()
    return value
