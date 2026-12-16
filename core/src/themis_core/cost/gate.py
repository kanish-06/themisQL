"""Cost-gate stage hook backed by read-only EXPLAIN (M6)."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from themis_core.cost.explain import ExplainError, explain_validated_readonly
from themis_core.cost.plan import ExplainSummary
from themis_core.cost.rules import CostThresholds, CostVerdict, classify_plan
from themis_core.guardrails import ValidatedSQL
from themis_core.orchestration.stages import CostAssessment
from themis_core.role_settings import StatementTimeout
from themis_core.schema import SchemaSnapshot

Explainer = Callable[..., ExplainSummary]


class CostGateStage:
    """Run read-only EXPLAIN and classify the plan as green, yellow or red.

    Implements the orchestrator's ``CostCheckHook`` interface. When EXPLAIN
    itself fails (for example a timeout or connection problem), the gate does
    not block execution: it returns a Yellow verdict with a structured
    ``cost_explain_unavailable`` warning so the executor timeout remains the
    final backstop.
    """

    def __init__(
        self,
        target_database_url: str,
        *,
        thresholds: CostThresholds | None = None,
        statement_timeout: StatementTimeout | str | None = None,
        explainer: Explainer = explain_validated_readonly,
        connect: Callable[..., Any] | None = None,
    ) -> None:
        if not target_database_url.strip():
            raise ValueError("target_database_url must not be empty")
        self._target_database_url = target_database_url
        self._thresholds = thresholds or CostThresholds()
        self._statement_timeout = statement_timeout
        self._explainer = explainer
        self._connect = connect

    def __call__(
        self,
        question: str,
        validated: ValidatedSQL,
        snapshot: SchemaSnapshot,
        attempt_number: int,
    ) -> CostAssessment:
        try:
            kwargs: dict[str, Any] = {"statement_timeout": self._statement_timeout}
            if self._connect is not None:
                kwargs["connect"] = self._connect
            summary = self._explainer(self._target_database_url, validated, **kwargs)
        except ExplainError as exc:
            warning = f"cost_explain_unavailable: {exc}"
            return CostAssessment(
                verdict=CostVerdict.YELLOW,
                reason="EXPLAIN unavailable; executing with cost warning",
                warnings=(warning,),
                payload={"error": str(exc), "sqlstate": exc.sqlstate},
            )

        classification = classify_plan(summary, self._thresholds)
        return CostAssessment(
            verdict=classification.verdict,
            reason=classification.reason,
            plan_digest=summary.plan_digest,
            estimated_rows=int(summary.max_plan_rows),
            warnings=classification.warnings,
            hints=classification.hints,
            explain_summary=summary,
            payload={
                "reasons": list(classification.reasons),
                "warnings": list(classification.warnings),
                "hints": list(classification.hints),
                "explain_summary": summary.to_dict(),
            },
        )
