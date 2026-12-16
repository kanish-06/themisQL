import pytest
from themis_core.cost.plan import (
    ExplainSummary,
    NestedLoopFinding,
    SeqScanFinding,
    SortHashFinding,
)
from themis_core.cost.rules import (
    CostThresholds,
    CostVerdict,
    classify_plan,
)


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


def _seq_scan(*, rows: float, has_filter: bool, relation: str = "orders") -> SeqScanFinding:
    return SeqScanFinding(
        relation=relation,
        plan_rows=rows,
        total_cost=50.0,
        has_filter=has_filter,
        filter_condition="(stat_cd = 'C')" if has_filter else None,
    )


def _nested_loop(
    *,
    outer_rows: float,
    inner_rows: float,
    is_cartesian: bool = False,
    join_filter: str | None = "(a.id = b.id)",
) -> NestedLoopFinding:
    return NestedLoopFinding(
        outer_rows=outer_rows,
        inner_rows=inner_rows,
        outer_node_type="Seq Scan",
        inner_node_type="Index Scan",
        join_filter=None if is_cartesian else join_filter,
        has_inner_join_predicate=not is_cartesian,
        row_product=outer_rows * inner_rows,
        is_cartesian=is_cartesian,
    )


def test_simple_cheap_plan_is_green() -> None:
    result = classify_plan(_summary())

    assert result.verdict is CostVerdict.GREEN
    assert result.reasons == ()
    assert result.warnings == ()
    assert result.hints == ()
    assert result.reason == ""


def test_total_cost_red_boundary_is_inclusive() -> None:
    thresholds = CostThresholds(max_total_cost=1_000.0)

    below = classify_plan(_summary(root_total_cost=999.99), thresholds)
    at = classify_plan(_summary(root_total_cost=1_000.0), thresholds)

    assert below.verdict is CostVerdict.YELLOW
    assert at.verdict is CostVerdict.RED
    assert "max_total_cost" in at.reasons[0]


def test_total_cost_yellow_band_uses_ratio() -> None:
    thresholds = CostThresholds(max_total_cost=1_000.0, yellow_cost_ratio=0.5)

    result = classify_plan(_summary(root_total_cost=500.0), thresholds)

    assert result.verdict is CostVerdict.YELLOW
    assert result.warnings[0].startswith("cost_yellow_total_cost")
    assert result.hints == ()


def test_large_unfiltered_seq_scan_is_yellow_with_warning() -> None:
    scan = _seq_scan(rows=50_000, has_filter=False)
    thresholds = CostThresholds(max_seq_scan_rows=10_000.0)

    result = classify_plan(
        _summary(seq_scans=(scan,), max_plan_rows=50_000.0, max_scan_rows=50_000.0),
        thresholds,
    )

    assert result.verdict is CostVerdict.YELLOW
    assert any("cost_warning_large_seq_scan:" in item for item in result.warnings)
    assert any("selective WHERE" in hint for hint in result.hints)


def test_large_filtered_seq_scan_is_yellow_but_distinct_warning() -> None:
    scan = _seq_scan(rows=50_000, has_filter=True)
    thresholds = CostThresholds(max_seq_scan_rows=10_000.0)

    result = classify_plan(_summary(seq_scans=(scan,)), thresholds)

    assert result.verdict is CostVerdict.YELLOW
    assert any("cost_warning_large_filtered_seq_scan:" in item for item in result.warnings)
    assert not any("unfiltered" in item for item in result.warnings)


def test_small_seq_scan_is_green() -> None:
    scan = _seq_scan(rows=500, has_filter=False)

    result = classify_plan(
        _summary(seq_scans=(scan,), max_plan_rows=500.0, max_scan_rows=500.0),
        CostThresholds(max_seq_scan_rows=10_000.0),
    )

    assert result.verdict is CostVerdict.GREEN


def test_cartesian_join_is_red_with_join_condition_hint() -> None:
    join = _nested_loop(outer_rows=1_000, inner_rows=1_000, is_cartesian=True)

    result = classify_plan(
        _summary(
            nested_loops=(join,),
            cartesian_joins=(join,),
            max_plan_rows=1_000.0,
        )
    )

    assert result.verdict is CostVerdict.RED
    assert any("cartesian join" in reason for reason in result.reasons)
    assert "Add an explicit join condition between the joined tables." in result.hints
    assert result.reason.startswith("cartesian join")


def test_nested_loop_with_high_outer_rows_is_red() -> None:
    join = _nested_loop(outer_rows=200_000, inner_rows=1)
    thresholds = CostThresholds(max_estimated_rows=100_000.0)

    result = classify_plan(
        _summary(nested_loops=(join,), max_plan_rows=200_000.0),
        thresholds,
    )

    assert result.verdict is CostVerdict.RED
    assert any("nested loop outer rows" in reason for reason in result.reasons)
    assert any("outer side" in hint for hint in result.hints)


def test_nested_loop_below_outer_row_threshold_is_not_red_from_join() -> None:
    join = _nested_loop(outer_rows=10, inner_rows=5)
    thresholds = CostThresholds(max_estimated_rows=100_000.0)

    result = classify_plan(_summary(nested_loops=(join,), max_plan_rows=10.0), thresholds)

    assert result.verdict is CostVerdict.GREEN


def test_high_estimated_rows_are_yellow() -> None:
    thresholds = CostThresholds(max_estimated_rows=50_000.0)

    result = classify_plan(_summary(max_plan_rows=50_000.0), thresholds)

    assert result.verdict is CostVerdict.YELLOW
    assert any("cost_warning_estimated_rows" in item for item in result.warnings)


def test_expensive_sort_and_hash_are_yellow() -> None:
    sort_node = SortHashFinding(node_type="Sort", plan_rows=10, total_cost=5_000.0)
    hash_node = SortHashFinding(node_type="Hash", plan_rows=10, total_cost=2_000.0)

    result = classify_plan(
        _summary(sorts=(sort_node,), hashes=(hash_node,)),
        CostThresholds(expensive_node_cost=1_000.0),
    )

    assert result.verdict is CostVerdict.YELLOW
    assert any("cost_warning_expensive_sort" in item for item in result.warnings)
    assert any("cost_warning_expensive_hash" in item for item in result.warnings)


def test_cheap_sort_and_hash_do_not_warn() -> None:
    node = SortHashFinding(node_type="Sort", plan_rows=10, total_cost=10.0)

    result = classify_plan(
        _summary(sorts=(node,), hashes=(node,)),
        CostThresholds(expensive_node_cost=1_000.0),
    )

    assert result.verdict is CostVerdict.GREEN


def test_red_takes_precedence_over_yellow_and_warnings_stay_structured() -> None:
    scan = _seq_scan(rows=50_000, has_filter=False)
    join = _nested_loop(outer_rows=1_000, inner_rows=1_000, is_cartesian=True)

    result = classify_plan(
        _summary(
            root_total_cost=2_000_000.0,
            max_plan_rows=50_000.0,
            max_scan_rows=50_000.0,
            seq_scans=(scan,),
            nested_loops=(join,),
            cartesian_joins=(join,),
        )
    )

    assert result.verdict is CostVerdict.RED
    assert any("max_total_cost" in reason for reason in result.reasons)
    assert any("large_seq_scan" in warning for warning in result.warnings)
    assert result.hints == tuple(dict.fromkeys(result.hints))


def test_thresholds_are_configurable_and_validated() -> None:
    result = classify_plan(
        _summary(root_total_cost=100.0),
        CostThresholds(max_total_cost=50.0),
    )
    assert result.verdict is CostVerdict.RED

    with pytest.raises(ValueError, match="max_total_cost"):
        CostThresholds(max_total_cost=0)
    with pytest.raises(ValueError, match="max_estimated_rows"):
        CostThresholds(max_estimated_rows=0)
    with pytest.raises(ValueError, match="max_seq_scan_rows"):
        CostThresholds(max_seq_scan_rows=0)
    with pytest.raises(ValueError, match="yellow_cost_ratio"):
        CostThresholds(yellow_cost_ratio=0)
    with pytest.raises(ValueError, match="expensive_node_cost"):
        CostThresholds(expensive_node_cost=0)


def test_amber_alias_maps_to_yellow() -> None:
    assert CostVerdict.AMBER.value == "yellow"
    assert CostVerdict.YELLOW.value == "yellow"
