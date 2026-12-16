"""``POST /ask`` request/response models and the C0 endpoint pipeline.

Generated SQL passes through the pure AST guardrail engine before execution;
only the AST-serialized, LIMIT-rewritten SQL reaches the read-only executor.
"""

from __future__ import annotations

from collections.abc import Callable
from functools import lru_cache
from typing import Any, Literal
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
    config: Literal["c0", "c1", "c2", "c3"] | None = Field(
        default=None,
        description="Optional pipeline preset; omit for legacy repair-capable C0 default.",
    )

    @field_validator("question")
    @classmethod
    def _question_must_not_be_blank(cls, value: str) -> str:
        stripped = value.strip()
        if not stripped:
            raise ValueError("question must not be blank")
        return stripped

    @field_validator("config", mode="before")
    @classmethod
    def _normalize_config(cls, value: Any) -> Any:
        if isinstance(value, str):
            return value.strip().lower()
        return value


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


class GroundingIssueResponse(BaseModel):
    """One ungrounded numeric or entity claim from the presenter check."""

    kind: str
    claim: str
    message: str


class GroundingResponse(BaseModel):
    """Structured result of programmatic summary grounding verification."""

    checked: bool = True
    passed: bool = True
    summary_retained: bool = True
    numbers_checked: int = 0
    entities_checked: int = 0
    issues: list[GroundingIssueResponse] = Field(default_factory=list)
    reason: str = ""


class MetricResponse(BaseModel):
    """Matched glossary metric shown in the provenance drawer."""

    id: str
    name: str
    match_type: str
    matched_term: str
    status: str
    description: str
    grain: str
    expression: str
    canonical_filters: list[str] = Field(default_factory=list)
    allowed_dimensions: list[str] = Field(default_factory=list)
    caveats: str | None = None


class EntityBindingResponse(BaseModel):
    """Matched semantic entity binding."""

    entity_type: str
    name: str
    canonical_name: str
    match_type: str
    matched_term: str


class AmbiguityResponse(BaseModel):
    """Ambiguity resolved or surfaced from the glossary."""

    term: str
    candidates: list[str] = Field(default_factory=list)
    reason: str = ""


class FewShotExampleResponse(BaseModel):
    """Retrieved glossary example shown as retrieval provenance."""

    id: str
    question: str
    sql: str
    matched_metrics: list[str] = Field(default_factory=list)
    matched_entities: list[str] = Field(default_factory=list)
    tags: list[str] = Field(default_factory=list)
    difficulty: str


class MetricBindingsResponse(BaseModel):
    """Full typed glossary bindings summary."""

    metrics: list[MetricResponse] = Field(default_factory=list)
    entities: list[EntityBindingResponse] = Field(default_factory=list)
    ambiguities: list[AmbiguityResponse] = Field(default_factory=list)
    required_filters: list[str] = Field(default_factory=list)
    default_exclusions: list[str] = Field(default_factory=list)
    join_grain: str | None = None
    top_k_examples: list[FewShotExampleResponse] = Field(default_factory=list)


class ClarificationOptionResponse(BaseModel):
    """One clickable clarification option for the frontend."""

    label: str
    value: str


class ClarificationResponse(BaseModel):
    """Clarification message and ambiguity chips for NEEDS_CLARIFICATION."""

    message: str
    options: list[ClarificationOptionResponse] = Field(default_factory=list)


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
    validated_sql: str | None = None
    tables_used: list[str] = Field(default_factory=list)
    metric_bindings: MetricBindingsResponse | None = None
    assumptions: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    explain_summary: dict[str, Any] | None = None
    attempts_used: int = 0
    audit_id: str | None = None
    replay_endpoint: str | None = None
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
    summary: str | None = None
    grounding: GroundingResponse | None = None
    clarification: ClarificationResponse | None = None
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
    config_name: str | None = None,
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
            from themis_core.config import (
                C0_CONFIG,
                C0_REPAIR_CONFIG,
                C1_CONFIG,
                C2_CONFIG,
                C3_CONFIG,
            )

            presets = {
                "c0": C0_CONFIG,
                "c1": C1_CONFIG,
                "c2": C2_CONFIG,
                "c3": C3_CONFIG,
            }
            if config_name is not None:
                normalized = config_name.strip().lower()
                if normalized not in presets:
                    raise AskError(
                        "Unknown pipeline config mode.",
                        http_status=422,
                        code="invalid_config",
                    )
                config = presets[normalized]
            else:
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
            app_database_url=app_database_url,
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

    from .serialization import serialize_pipeline_result

    return serialize_pipeline_result(result)
