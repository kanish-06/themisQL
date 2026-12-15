"""Shared C0 single-shot pipeline: full DDL -> LLM -> guardrails -> executor.

This is the production path used by ``POST /ask`` and by the evaluation runner.
Candidate SQL must pass the pure AST guardrail engine before the hardened
executor runs the AST-serialized, LIMIT-rewritten SQL.
"""

from __future__ import annotations

import hashlib
import json
import time
from collections.abc import Callable
from dataclasses import dataclass
from enum import StrEnum
from typing import Any

from themis_llm import LLMClient, build_c0_prompts

from themis_core.config import C0_CONFIG, PipelineConfig
from themis_core.executor import (
    DEFAULT_MAX_ROWS,
    ExecutionResult,
    execute_readonly,
)
from themis_core.guardrails import (
    GuardrailRejection,
    GuardrailReport,
    ValidatedSQL,
    validate_sql,
)
from themis_core.role_settings import StatementTimeout, load_statement_timeout
from themis_core.schema import (
    SchemaSnapshot,
    introspect_analytics,
    render_full_ddl,
    schema_fingerprint,
)

ExecuteReadOnly = Callable[..., ExecutionResult]


class PipelineStatus(StrEnum):
    """Terminal outcomes possible in the C0 pipeline."""

    ANSWERED = "answered"
    NEEDS_CLARIFICATION = "needs_clarification"
    REJECTED_UNSAFE = "rejected_unsafe"


@dataclass(frozen=True, slots=True)
class PipelineResult:
    """One C0 generation plus execution, with provenance for the caller."""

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


def run_c0(
    question: str,
    *,
    target_database_url: str,
    llm_client: LLMClient,
    max_rows: int = DEFAULT_MAX_ROWS,
    statement_timeout: StatementTimeout | str | None = None,
    schema_snapshot: SchemaSnapshot | None = None,
    execute: ExecuteReadOnly | None = None,
) -> PipelineResult:
    """Run the C0 baseline for one question through the guardrail engine.

    The LLM's candidate SQL is validated and rewritten purely in memory; only the
    resulting ``ValidatedSQL`` reaches the executor. Policy rejections return a
    ``REJECTED_UNSAFE`` result with a structured error, code and report. The
    evaluation runner may pass a prebuilt ``schema_snapshot``.
    """

    if not question.strip():
        raise ValueError("question must not be empty")
    if max_rows < 1:
        raise ValueError("max_rows must be at least 1")

    started = time.perf_counter()
    snapshot = schema_snapshot or introspect_analytics(target_database_url)
    ddl = render_full_ddl(snapshot)
    fingerprint = schema_fingerprint(snapshot)
    timeout = (
        statement_timeout
        if isinstance(statement_timeout, StatementTimeout)
        else load_statement_timeout(statement_timeout)
    )

    request = build_c0_prompts(question, ddl)
    prompt_hash = _hash_prompt(request.system_prompt, request.user_prompt)

    llm_started = time.perf_counter()
    response = llm_client.generate(request)
    llm_latency_ms = (time.perf_counter() - llm_started) * 1000.0

    common: dict[str, Any] = {
        "question": question,
        "tables_used": tuple(response.tables_used),
        "assumptions": tuple(response.assumptions),
        "llm_latency_ms": llm_latency_ms,
        "schema_fingerprint": fingerprint,
        "prompt_hash": prompt_hash,
        "model": str(getattr(llm_client, "model", "unknown")),
        "base_url_host": str(getattr(llm_client, "base_url_host", "unknown")),
        "config": C0_CONFIG,
        "statement_timeout": timeout.raw,
        "max_rows": max_rows,
    }

    if response.sql is None:
        return PipelineResult(
            status=PipelineStatus.NEEDS_CLARIFICATION,
            sql=None,
            columns=(),
            rows=(),
            truncated=False,
            row_count=0,
            execution_latency_ms=None,
            total_latency_ms=(time.perf_counter() - started) * 1000.0,
            **common,
        )

    try:
        validated: ValidatedSQL = validate_sql(
            response.sql,
            snapshot,
            max_rows=max_rows,
        )
    except GuardrailRejection as exc:
        return PipelineResult(
            status=PipelineStatus.REJECTED_UNSAFE,
            sql=response.sql,
            validated_sql=None,
            guardrail_report=exc.report,
            error=exc.message,
            error_code=exc.code.value,
            columns=(),
            rows=(),
            truncated=False,
            row_count=0,
            execution_latency_ms=None,
            total_latency_ms=(time.perf_counter() - started) * 1000.0,
            **common,
        )

    executor = execute if execute is not None else execute_readonly
    execution = executor(
        target_database_url,
        validated,
        max_rows=max_rows,
        statement_timeout=timeout,
    )

    return PipelineResult(
        status=PipelineStatus.ANSWERED,
        sql=validated.sql,
        validated_sql=validated.sql,
        guardrail_report=validated.report,
        error=None,
        error_code=None,
        columns=execution.columns,
        rows=execution.rows,
        truncated=execution.truncated,
        row_count=execution.row_count,
        execution_latency_ms=execution.elapsed_ms,
        total_latency_ms=(time.perf_counter() - started) * 1000.0,
        **common,
    )


def _hash_prompt(system_prompt: str, user_prompt: str) -> str:
    canonical = json.dumps(
        {"system_prompt": system_prompt, "user_prompt": user_prompt},
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()
