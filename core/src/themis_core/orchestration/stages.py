"""Pluggable stage hooks for triage, context, cost checking and presentation.

M3 runs the C0 implementations only. M4-M7 can replace a hook without changing
the orchestrator's state machine or repair policy.
M5 adds glossary-aware context building (C2 preset).
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any, Protocol

from themis_core.cost.plan import ExplainSummary
from themis_core.cost.rules import CostVerdict as CostVerdict
from themis_core.executor import ExecutionResult
from themis_core.guardrails import GuardrailReport, ValidatedSQL
from themis_core.index import PruneConfig, render_pruned_ddl_for_pipeline
from themis_core.schema import (
    SchemaSnapshot,
    introspect_analytics,
    render_full_ddl,
    schema_fingerprint,
)
from themis_core.semantic import (
    MetricBindings,
    resolve_question,
)
from themis_core.semantic.loader import load_all


class TriageKind(StrEnum):
    """Deterministic triage outcome for a question."""

    DATA_QUESTION = "data_question"
    NEEDS_CLARIFICATION = "needs_clarification"
    OUT_OF_SCOPE = "out_of_scope"


@dataclass(frozen=True, slots=True)
class TriageDecision:
    """Result of the cheap pre-generation triage stage."""

    kind: TriageKind = TriageKind.DATA_QUESTION
    detail: str = ""


class TriageHook(Protocol):
    """Callable stage interface for deterministic triage."""

    def __call__(self, question: str) -> TriageDecision: ...


class NoOpTriage:
    """C0/M3 triage: every non-empty question proceeds to context building."""

    def __call__(self, question: str) -> TriageDecision:
        return TriageDecision(detail="C0 triage pass-through")


@dataclass(frozen=True, slots=True)
class ContextBuildResult:
    """Schema context supplied to generation and repair prompts."""

    snapshot: SchemaSnapshot
    ddl: str
    schema_fingerprint: str
    metric_bindings: MetricBindings | None = None


class ContextBuilder(Protocol):
    """Callable stage interface for context construction."""

    def __call__(self, question: str) -> ContextBuildResult: ...


class FullDdlContextBuilder:
    """C0 context hook: render every curated analytics view as full DDL."""

    def __init__(
        self,
        target_database_url: str,
        *,
        snapshot: SchemaSnapshot | None = None,
        introspect: Callable[..., SchemaSnapshot] = introspect_analytics,
    ) -> None:
        self._target_database_url = target_database_url
        self._snapshot = snapshot
        self._introspect = introspect

    def __call__(self, question: str) -> ContextBuildResult:
        snapshot = self._snapshot or self._introspect(self._target_database_url)
        return ContextBuildResult(
            snapshot=snapshot,
            ddl=render_full_ddl(snapshot),
            schema_fingerprint=schema_fingerprint(snapshot),
        )


class PrunedContextBuilder:
    """M4 context hook: retrieve and prune schema to relevant tables/columns."""

    def __init__(
        self,
        target_database_url: str,
        app_database_url: str,
        *,
        snapshot: SchemaSnapshot | None = None,
        prune_config: PruneConfig | None = None,
    ) -> None:
        self._target_database_url = target_database_url
        self._app_database_url = app_database_url
        self._snapshot = snapshot
        self._prune_config = prune_config or PruneConfig()

    def __call__(self, question: str) -> ContextBuildResult:
        pruned_ddl, snapshot, fp = render_pruned_ddl_for_pipeline(
            question=question,
            app_dsn=self._app_database_url,
            target_dsn=self._target_database_url,
            prune_config=self._prune_config,
        )
        # Use provided snapshot if available, otherwise use the one from introspection
        final_snapshot = self._snapshot or snapshot
        return ContextBuildResult(
            snapshot=final_snapshot,
            ddl=pruned_ddl,
            schema_fingerprint=fp,
        )


class GlossaryAwareContextBuilder:
    """M5 context hook: pruned schema + glossary metric bindings + few-shot examples.

    Used by C2 preset (pruned schema + glossary enabled, single shot).
    Resolves question to metric bindings, injects required filters, default exclusions,
    and top-k few-shot examples into the prompt DDL.
    """

    def __init__(
        self,
        target_database_url: str,
        app_database_url: str,
        *,
        snapshot: SchemaSnapshot | None = None,
        prune_config: PruneConfig | None = None,
        glossary_path: str = "semantic/glossary.yaml",
        tables_path: str = "semantic/tables.yaml",
        examples_path: str = "semantic/examples.yaml",
        top_k_examples: int = 3,
    ) -> None:
        self._target_database_url = target_database_url
        self._app_database_url = app_database_url
        self._snapshot = snapshot
        self._prune_config = prune_config or PruneConfig()
        self._glossary_path = glossary_path
        self._tables_path = tables_path
        self._examples_path = examples_path
        self._top_k_examples = top_k_examples
        # Load semantic catalogs once at init
        self._glossary, self._tables_catalog, self._examples_bank = load_all(
            glossary_path, tables_path, examples_path
        )

    def __call__(self, question: str) -> ContextBuildResult:
        # Get pruned DDL from M4 retrieval
        pruned_ddl, snapshot, fp = render_pruned_ddl_for_pipeline(
            question=question,
            app_dsn=self._app_database_url,
            target_dsn=self._target_database_url,
            prune_config=self._prune_config,
        )
        final_snapshot = self._snapshot or snapshot

        # Resolve question to metric bindings
        bindings = resolve_question(
            question,
            self._glossary,
            self._tables_catalog,
            self._examples_bank,
            top_k_examples=self._top_k_examples,
        )

        # Inject glossary bindings into DDL as a DEFINITIONS block
        enhanced_ddl = self._inject_glossary_into_ddl(pruned_ddl, bindings)

        return ContextBuildResult(
            snapshot=final_snapshot,
            ddl=enhanced_ddl,
            schema_fingerprint=fp,
            metric_bindings=bindings,
        )

    def _inject_glossary_into_ddl(self, base_ddl: str, bindings: MetricBindings) -> str:
        """Inject metric definitions, required filters, and few-shots
        as a DEFINITIONS comment block.
        """
        if not bindings.has_metrics() and not bindings.top_k_examples:
            return base_ddl

        parts = [base_ddl, "", "-- ============================================================"]
        parts.append("-- themisQL Metric Glossary Bindings (M5 / C2)")
        parts.append("-- ============================================================")

        if bindings.has_metrics():
            parts.append("-- MATCHED METRICS:")
            for mm in bindings.metrics:
                m = mm.metric
                parts.append(f"--   {m.id} ({m.name}) [{mm.match_type}]")
                parts.append(f"--     grain: {m.grain}")
                parts.append(f"--     expression: {m.expression}")
                if m.canonical_filters:
                    parts.append(f"--     canonical_filters: {', '.join(m.canonical_filters)}")
                if m.allowed_dimensions:
                    parts.append(f"--     allowed_dimensions: {', '.join(m.allowed_dimensions)}")
                if m.caveats:
                    parts.append(f"--     caveats: {m.caveats}")

        if bindings.required_filters:
            parts.append("-- REQUIRED FILTERS (must appear in query):")
            for rf in bindings.required_filters:
                parts.append(f"--   {rf}")

        if bindings.default_exclusions:
            parts.append("-- DEFAULT EXCLUSIONS (must appear in query):")
            for de in bindings.default_exclusions:
                parts.append(f"--   {de}")

        if bindings.top_k_examples:
            parts.append("-- FEW-SHOT EXAMPLES:")
            for ex in bindings.top_k_examples:
                parts.append(f"--   Q: {ex.question}")
                parts.append(f"--   SQL: {ex.sql.replace(chr(10), ' ')}")

        if bindings.ambiguities:
            parts.append("-- AMBIGUITIES DETECTED (clarify if needed):")
            for amb in bindings.ambiguities:
                parts.append(
                    f"--   term='{amb.term}' candidates={amb.candidates} reason={amb.reason}"
                )

        parts.append("-- ============================================================")
        return "\n".join(parts)


@dataclass(frozen=True, slots=True)
class CostAssessment:
    """Structured result of the cost-check hook."""

    verdict: CostVerdict = CostVerdict.GREEN
    reason: str = ""
    plan_digest: str | None = None
    estimated_rows: int | None = None
    warnings: tuple[str, ...] = ()
    hints: tuple[str, ...] = ()
    explain_summary: ExplainSummary | None = None
    payload: dict[str, Any] = field(default_factory=dict)


class CostCheckHook(Protocol):
    """Callable stage interface for the EXPLAIN-based cost gate."""

    def __call__(
        self,
        question: str,
        validated: ValidatedSQL,
        snapshot: SchemaSnapshot,
        attempt_number: int,
    ) -> CostAssessment: ...


class PassThroughCostCheck:
    """C0/C1/C2 cost hook: never inspects the database and always returns green."""

    def __call__(
        self,
        question: str,
        validated: ValidatedSQL,
        snapshot: SchemaSnapshot,
        attempt_number: int,
    ) -> CostAssessment:
        return CostAssessment(reason="cost gate disabled (C0/M3 pass-through)")


@dataclass(frozen=True, slots=True)
class PresentationInput:
    """Bounded data made available to the presenter."""

    question: str
    columns: tuple[str, ...]
    rows: tuple[tuple[Any, ...], ...]
    truncated: bool
    row_count: int | None = None
    warnings: tuple[str, ...] = ()
    guardrail_report: GuardrailReport | None = None


@dataclass(frozen=True, slots=True)
class Presentation:
    """Presenter output including the grounded summary and safe fallback metadata."""

    summary: str | None = None
    chart: dict[str, Any] | None = None
    warnings: tuple[str, ...] = ()
    grounding: dict[str, Any] | None = None
    payload: dict[str, Any] = field(default_factory=dict)


class Presenter(Protocol):
    """Callable stage interface for structured presentation."""

    def __call__(self, value: PresentationInput) -> Presentation: ...


class PassThroughPresenter:
    """M3 presenter: forwards the structured execution result unchanged."""

    def __call__(self, value: PresentationInput) -> Presentation:
        return Presentation(warnings=value.warnings)


def execution_presentation_input(
    *,
    question: str,
    execution: ExecutionResult,
    warnings: tuple[str, ...] = (),
    guardrail_report: GuardrailReport | None = None,
) -> PresentationInput:
    """Build the bounded presenter input from an execution result."""

    return PresentationInput(
        question=question,
        columns=execution.columns,
        rows=execution.rows,
        truncated=execution.truncated,
        row_count=execution.row_count,
        warnings=warnings,
        guardrail_report=guardrail_report,
    )
