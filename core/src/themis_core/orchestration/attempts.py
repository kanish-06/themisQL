"""Immutable per-attempt audit records."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from themis_core.orchestration.events import utcnow
from themis_core.orchestration.failures import FailureClass


@dataclass(frozen=True, slots=True)
class AttemptRecord:
    """One generation attempt, including sanitized failure evidence."""

    request_id: str
    attempt_number: int
    prompt_hash: str
    raw_sql: str | None
    validated_sql: str | None = None
    failure_class: FailureClass | None = None
    sanitized_error: str | None = None
    guardrail_report: dict[str, Any] | None = None
    latency_ms: float | None = None
    prompt_tokens: int | None = None
    completion_tokens: int | None = None
    sql_fingerprint: str | None = None
    security_event: bool = False
    llm_latency_ms: float | None = None
    execution_latency_ms: float | None = None
    explain_summary: dict[str, Any] | None = None
    created_at: datetime = field(default_factory=utcnow)

    def __post_init__(self) -> None:
        if self.attempt_number < 1:
            raise ValueError("attempt_number must be at least 1")
        if self.prompt_tokens is not None and self.prompt_tokens < 0:
            raise ValueError("prompt_tokens must not be negative")
        if self.completion_tokens is not None and self.completion_tokens < 0:
            raise ValueError("completion_tokens must not be negative")
