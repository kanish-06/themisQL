"""Typed request/response models shared by LLM clients."""

from typing import Any

from pydantic import BaseModel, ConfigDict

# The structured output requested from the model. Tool use is forced with this
# input schema; the cache key includes the full schema.
SQL_OUTPUT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "sql": {
            "type": ["string", "null"],
            "description": "A single read-only SQL statement, or null when no SQL is appropriate.",
        },
        "tables_used": {
            "type": "array",
            "items": {"type": "string"},
            "description": "Analytics views or tables referenced by the SQL.",
        },
        "assumptions": {
            "type": "array",
            "items": {"type": "string"},
            "description": "Explicit assumptions made while producing the SQL.",
        },
    },
    "required": ["sql", "tables_used", "assumptions"],
    "additionalProperties": False,
}


class LLMConfigurationError(ValueError):
    """Raised when LLM client configuration is missing or unsupported."""


class LLMRequestError(RuntimeError):
    """Raised when an LLM provider HTTP request fails."""


class LLMHTTPError(LLMRequestError):
    """Raised for a non-2xx provider response after any retries."""

    def __init__(self, message: str, *, status_code: int, attempts: int) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.attempts = attempts


class LLMResponseError(RuntimeError):
    """Raised when the provider response does not match the output schema."""


class LLMInvalidOutputError(LLMResponseError):
    """Raised when initial and reformat-retry outputs are both invalid."""


class LLMRequest(BaseModel):
    """One generation request.

    ``temperature`` is part of the canonical request and cache key. The
    OpenAI-compatible client only supports the benchmark default of ``0.0`` and
    rejects other values.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    system_prompt: str
    user_prompt: str
    temperature: float = 0.0


class LLMResponse(BaseModel):
    """Structured SQL generation output."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    sql: str | None
    tables_used: list[str]
    assumptions: list[str]
