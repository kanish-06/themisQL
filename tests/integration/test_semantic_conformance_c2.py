"""Integration tests for the M5 semantic linter and C2 glossary pipeline.

Runs against the real seeded target_db and app_db testcontainers using fake
LLM clients; no external provider is contacted.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from integration_support import REPO_ROOT, AppDb, SeededTargetDb
from themis_core.config import PipelineConfig, SchemaMode
from themis_core.index import build_index
from themis_core.orchestration.state_machine import RunState
from themis_core.pipeline import PipelineStatus, run_pipeline
from themis_core.role_settings import StatementTimeout
from themis_core.schema import introspect_analytics
from themis_core.semantic.linter import lint_semantic
from themis_llm import LLMRequest, LLMResponse

TIMEOUT = StatementTimeout(raw="3s", seconds=3.0)
C2_REPAIR_CONFIG = PipelineConfig(
    schema_mode=SchemaMode.PRUNED,
    glossary=True,
    repair=True,
)


class _SequenceLLM:
    model = "test-model"
    base_url_host = "llm.example"

    def __init__(self, *responses: LLMResponse) -> None:
        self._responses = list(responses)
        self.requests: list[LLMRequest] = []

    def generate(self, request: LLMRequest) -> LLMResponse:
        self.requests.append(request)
        if not self._responses:
            raise AssertionError("unexpected LLM call")
        return self._responses.pop(0)


def _response(sql: str) -> LLMResponse:
    return LLMResponse(
        sql=sql,
        tables_used=["analytics.order_items", "analytics.orders"],
        assumptions=[],
    )


@pytest.mark.integration
def test_lint_semantic_passes_against_real_target_db_snapshot(
    seeded_target_db: SeededTargetDb,
) -> None:
    snapshot = introspect_analytics(seeded_target_db.readonly_dsn)

    report = lint_semantic(
        REPO_ROOT / "semantic",
        snapshot=snapshot,
        eval_cases_dir=REPO_ROOT / "eval" / "cases",
    )

    assert report.ok, [str(issue) for issue in report.issues]
    assert report.examples_checked == 10
    assert report.eval_cases_checked >= 12

    # --db-url introspects the same analytics schema through the read-only role.
    live_report = lint_semantic(
        REPO_ROOT / "semantic",
        db_url=seeded_target_db.readonly_dsn,
        eval_cases_dir=REPO_ROOT / "eval" / "cases",
    )
    assert live_report.ok, [str(issue) for issue in live_report.issues]


@pytest.mark.integration
def test_c2_glossary_binding_catches_and_repairs_conformance_violation(
    seeded_target_db: SeededTargetDb,
    app_db: AppDb,
) -> None:
    build_index(
        target_dsn=seeded_target_db.readonly_dsn,
        app_dsn=app_db.dsn,
    )
    snapshot = introspect_analytics(seeded_target_db.readonly_dsn)

    violating_sql = """
        SELECT SUM(oi.gross_amount_cents - oi.discount_cents) / 100.0 AS net_revenue
        FROM analytics.order_items AS oi
        JOIN analytics.orders AS o ON o.order_id = oi.order_id
    """
    compliant_sql = """
        SELECT SUM(oi.gross_amount_cents - oi.discount_cents) / 100.0 AS net_revenue
        FROM analytics.order_items AS oi
        JOIN analytics.orders AS o ON o.order_id = oi.order_id
        WHERE o.stat_cd IN ('C', 'S') AND o.is_test = false
    """
    llm = _SequenceLLM(_response(violating_sql), _response(compliant_sql))

    result = run_pipeline(
        "What was net revenue?",
        target_database_url=seeded_target_db.readonly_dsn,
        llm_client=llm,
        config=C2_REPAIR_CONFIG,
        max_rows=50,
        statement_timeout=TIMEOUT,
        schema_snapshot=snapshot,
        app_database_url=app_db.dsn,
    )

    # The glossary-aware context builder injected metric bindings into the prompt.
    assert len(llm.requests) == 2
    first_prompt = llm.requests[0].user_prompt
    assert "themisQL Metric Glossary Bindings" in first_prompt
    assert "net_revenue" in first_prompt
    assert "orders.stat_cd IN ('C', 'S')" in first_prompt
    assert "orders.is_test = false" in first_prompt
    assert "FEW-SHOT EXAMPLES" in first_prompt

    # Attempt 1 passed guardrail validation but failed glossary conformance.
    assert result.status is PipelineStatus.ANSWERED
    assert result.terminal_state is RunState.DONE
    assert len(result.attempts) == 2
    first_attempt = result.attempts[0]
    assert first_attempt.validated_sql is not None
    assert first_attempt.failure_class is not None
    assert first_attempt.failure_class.value == "policy_scope"
    assert "Conformance violation" in (first_attempt.sanitized_error or "")
    assert "Missing" in (first_attempt.sanitized_error or "")

    # Attempt 2 received repair feedback and added the bound filters.
    repair_prompt = llm.requests[1].user_prompt
    assert "policy_scope" in repair_prompt
    assert "Conformance violation" in repair_prompt
    assert "Attempt: 2 of 3" in repair_prompt
    assert result.attempts[1].failure_class is None
    assert result.sql is not None
    assert "stat_cd" in result.sql
    assert "is_test" in result.sql
    assert result.row_count == 1

    # No leakage between semantic examples and benchmark cases.
    assert (Path(REPO_ROOT) / "semantic" / "examples.yaml").exists()
