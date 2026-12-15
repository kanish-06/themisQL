"""Shared C0 single-shot pipeline: full DDL -> LLM -> minimal executor.

This is the production path used by ``POST /ask`` and by the evaluation runner.
It is **UNSAFE BEYOND LOCALHOST** until M2 because the generated SQL is executed
without any AST validation, LIMIT rewriting or catalog policy.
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
    """Run the C0 baseline for one question.

    **UNSAFE BEYOND LOCALHOST:** ``llm_client`` output is executed verbatim by the
    minimal executor. No AST guardrail exists until M2. The evaluation runner may
    pass a prebuilt ``schema_snapshot`` so it introspects once per run.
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
        "sql": response.sql,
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
        response.sql,
        max_rows=max_rows,
        statement_timeout=timeout,
    )

    return PipelineResult(
        status=PipelineStatus.ANSWERED,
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
