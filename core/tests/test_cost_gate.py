from typing import Any

import pytest
from themis_core.cost.explain import ExplainError
from themis_core.cost.gate import CostGateStage
from themis_core.cost.plan import (
    ExplainSummary,
    NestedLoopFinding,
    SeqScanFinding,
)
from themis_core.cost.rules import CostThresholds, CostVerdict
from themis_core.guardrails import validate_sql
from themis_core.schema import SchemaColumn, SchemaSnapshot, SchemaView

DSN = "postgresql://ask_readonly@localhost/db"


def _snapshot() -> SchemaSnapshot:
    return SchemaSnapshot(
        views=(
            SchemaView(
                name="t",
                comment=None,
                columns=(SchemaColumn("n", "integer", True, None),),
            ),
        )
    )


def _validated() -> Any:
    return validate_sql("SELECT n FROM t", _snapshot(), max_rows=200)


def _summary(**overrides: object) -> ExplainSummary:
    base: dict[str, object] = {
        "root_node_type": "Seq Scan",
        "root_total_cost": 100.0,
        "root_plan_rows": 100.0,
        "max_plan_rows": 100.0,
        "max_scan_rows": 100.0,
        "node_count": 1,
        "plan_digest": "d" * 64,
    }
    base.update(overrides)
    return ExplainSummary(**base)  # type: ignore[arg-type]


def test_gate_returns_green_assessment_with_summary() -> None:
    stage = CostGateStage(DSN, explainer=lambda dsn, validated, **kwargs: _summary())

    assessment = stage("q", _validated(), _snapshot(), 1)

    assert assessment.verdict is CostVerdict.GREEN
    assert assessment.plan_digest == "d" * 64
    assert assessment.estimated_rows == 100
    assert assessment.warnings == ()
    assert assessment.explain_summary is not None
    assert assessment.payload["explain_summary"]["plan_digest"] == "d" * 64


def test_gate_returns_yellow_warnings_for_large_seq_scan() -> None:
    scan = SeqScanFinding(
        relation="orders",
        plan_rows=50_000,
        total_cost=900.0,
        has_filter=False,
        filter_condition=None,
    )
    stage = CostGateStage(
        DSN,
        thresholds=CostThresholds(max_seq_scan_rows=10_000.0),
        explainer=lambda dsn, validated, **kwargs: _summary(
            seq_scans=(scan,),
            max_plan_rows=50_000.0,
            max_scan_rows=50_000.0,
        ),
    )

    assessment = stage("q", _validated(), _snapshot(), 1)

    assert assessment.verdict is CostVerdict.YELLOW
    assert any("cost_warning_large_seq_scan" in item for item in assessment.warnings)
    assert assessment.hints


def test_gate_returns_red_for_cartesian_join() -> None:
    join = NestedLoopFinding(
        outer_rows=1_000,
        inner_rows=1_000,
        outer_node_type="Seq Scan",
        inner_node_type="Seq Scan",
        join_filter=None,
        has_inner_join_predicate=False,
        row_product=1_000_000,
        is_cartesian=True,
    )
    stage = CostGateStage(
        DSN,
        explainer=lambda dsn, validated, **kwargs: _summary(
            nested_loops=(join,),
            cartesian_joins=(join,),
        ),
    )

    assessment = stage("q", _validated(), _snapshot(), 1)

    assert assessment.verdict is CostVerdict.RED
    assert "cartesian join" in assessment.reason
    assert "explicit join condition" in assessment.reason


def test_gate_treats_explain_failure_as_yellow_warning() -> None:
    def _failing(dsn: str, validated: Any, **kwargs: Any) -> ExplainSummary:
        raise ExplainError("canceling statement due to statement timeout", timed_out=True)

    stage = CostGateStage(DSN, explainer=_failing)

    assessment = stage("q", _validated(), _snapshot(), 1)

    assert assessment.verdict is CostVerdict.YELLOW
    assert assessment.warnings[0].startswith("cost_explain_unavailable:")
    assert assessment.explain_summary is None


def test_gate_passes_timeout_and_connection_factory() -> None:
    seen: dict[str, Any] = {}

    def _explainer(dsn: str, validated: Any, **kwargs: Any) -> ExplainSummary:
        seen["dsn"] = dsn
        seen["validated"] = validated
        seen["kwargs"] = kwargs
        return _summary()

    connect = object()
    stage = CostGateStage(
        DSN,
        statement_timeout="2s",
        explainer=_explainer,
        connect=connect,  # type: ignore[arg-type]
    )

    stage("q", _validated(), _snapshot(), 1)

    assert seen["dsn"] == DSN
    assert seen["kwargs"]["statement_timeout"] == "2s"
    assert seen["kwargs"]["connect"] is connect


def test_gate_rejects_empty_dsn() -> None:
    with pytest.raises(ValueError, match="target_database_url"):
        CostGateStage("  ")
