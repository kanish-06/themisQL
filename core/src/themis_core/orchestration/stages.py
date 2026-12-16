"""Pluggable stage hooks for triage, context, cost checking and presentation.

M3 runs the C0 implementations only. M4-M7 can replace a hook without changing
the orchestrator's state machine or repair policy.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any, Protocol

from themis_core.executor import ExecutionResult
from themis_core.guardrails import GuardrailReport
from themis_core.index import PruneConfig, render_pruned_ddl_for_pipeline
from themis_core.schema import (
    SchemaSnapshot,
    introspect_analytics,
    render_full_ddl,
    schema_fingerprint,
)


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


class CostVerdict(StrEnum):
    """Cost-gate verdict; M3 only emits ``GREEN``."""

    GREEN = "green"
    AMBER = "amber"
    RED = "red"


@dataclass(frozen=True, slots=True)
class CostAssessment:
    """Structured result of the cost-check hook."""

    verdict: CostVerdict = CostVerdict.GREEN
    reason: str = ""
    plan_digest: str | None = None
    estimated_rows: int | None = None
    payload: dict[str, Any] = field(default_factory=dict)


class CostCheckHook(Protocol):
    """Callable stage interface for the future EXPLAIN-based cost gate."""

    def __call__(
        self,
        question: str,
        validated_sql: str,
        snapshot: SchemaSnapshot,
        attempt_number: int,
    ) -> CostAssessment: ...


class PassThroughCostCheck:
    """M3/C0 cost hook: never inspects the database and always returns green."""

    def __call__(
        self,
        question: str,
        validated_sql: str,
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
    warnings: tuple[str, ...] = ()
    guardrail_report: GuardrailReport | None = None


@dataclass(frozen=True, slots=True)
class Presentation:
    """Presenter output; later milestones can add summaries and chart specs."""

    summary: str | None = None
    chart: dict[str, Any] | None = None
    warnings: tuple[str, ...] = ()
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
        warnings=warnings,
        guardrail_report=guardrail_report,
    )
