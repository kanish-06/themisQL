import json
from typing import Any

import pytest
from themis_core.cost.plan import (
    CARTESIAN_ROW_PRODUCT_THRESHOLD,
    parse_explain_json,
)


def _plan(node: dict[str, Any]) -> list[dict[str, Any]]:
    return [{"Plan": node}]


def _seq_scan(
    relation: str = "orders",
    *,
    rows: float = 45_000,
    cost: float = 900.0,
    **extra: Any,
) -> dict[str, Any]:
    return {
        "Node Type": "Seq Scan",
        "Relation Name": relation,
        "Plan Rows": rows,
        "Total Cost": cost,
        **extra,
    }


def _nested_loop(
    outer: dict[str, Any],
    inner: dict[str, Any],
    **extra: Any,
) -> dict[str, Any]:
    return {
        "Node Type": "Nested Loop",
        "Plan Rows": float(outer.get("Plan Rows", 0)) * 1.5,
        "Total Cost": 5_000.0,
        "Plans": [outer, inner],
        **extra,
    }


def test_parses_root_seq_scan_metrics() -> None:
    raw = _plan(_seq_scan(rows=45_964, cost=1_234.5, Filter="(stat_cd = 'C')"))

    summary = parse_explain_json(raw)

    assert summary.root_node_type == "Seq Scan"
    assert summary.root_total_cost == 1_234.5
    assert summary.root_plan_rows == 45_964.0
    assert summary.max_plan_rows == 45_964.0
    assert summary.max_scan_rows == 45_964.0
    assert len(summary.seq_scans) == 1
    scan = summary.seq_scans[0]
    assert scan.relation == "orders"
    assert scan.has_filter is True
    assert scan.filter_condition == "(stat_cd = 'C')"
    assert summary.node_count == 1
    assert len(summary.plan_digest) == 64


def test_unfiltered_seq_scan_is_reported_without_filter() -> None:
    summary = parse_explain_json(_plan(_seq_scan()))

    assert summary.seq_scans[0].has_filter is False
    assert summary.seq_scans[0].filter_condition is None


def test_nested_loop_with_join_filter_is_not_cartesian() -> None:
    outer = _seq_scan("customers", rows=18_000)
    inner = _seq_scan("orders", rows=50_000)
    raw = _plan(
        _nested_loop(
            outer,
            inner,
            **{"Join Filter": "(o.customer_id = c.customer_id)"},
        )
    )

    summary = parse_explain_json(raw)

    assert len(summary.nested_loops) == 1
    assert summary.nested_loops[0].join_filter is not None
    assert summary.nested_loops[0].is_cartesian is False
    assert summary.cartesian_joins == ()


def test_indexed_nested_loop_with_index_cond_is_not_cartesian() -> None:
    """PostgreSQL pushes the join condition into the inner Index Cond."""
    outer = _seq_scan("customers", rows=18_000)
    inner = {
        "Node Type": "Index Scan",
        "Relation Name": "orders",
        "Index Name": "orders_customer_idx",
        "Plan Rows": 3,
        "Total Cost": 10.0,
        "Index Cond": "(customer_id = c.customer_id)",
    }
    raw = _plan(_nested_loop(outer, inner))

    summary = parse_explain_json(raw)

    assert len(summary.nested_loops) == 1
    loop = summary.nested_loops[0]
    assert loop.join_filter is None
    assert loop.has_inner_join_predicate is True
    assert loop.is_cartesian is False
    assert summary.cartesian_joins == ()
    assert loop.row_product == 54_000.0


@pytest.mark.parametrize("predicate_key", ["Recheck Cond", "Filter"])
def test_inner_recheck_or_filter_predicate_prevents_cartesian_flag(predicate_key: str) -> None:
    outer = _seq_scan("customers", rows=18_000)
    inner = {
        "Node Type": "Bitmap Heap Scan",
        "Relation Name": "orders",
        "Plan Rows": 5,
        "Total Cost": 20.0,
        predicate_key: "(customer_id = c.customer_id)",
    }
    raw = _plan(_nested_loop(outer, inner))

    summary = parse_explain_json(raw)

    assert summary.cartesian_joins == ()
    assert summary.nested_loops[0].has_inner_join_predicate is True


def test_nested_loop_with_parameterized_index_cond_in_subtree_is_not_cartesian() -> None:
    outer = _seq_scan("customers", rows=18_000)
    inner = {
        "Node Type": "Bitmap Heap Scan",
        "Relation Name": "orders",
        "Plan Rows": 4,
        "Total Cost": 15.0,
        "Plans": [
            {
                "Node Type": "Bitmap Index Scan",
                "Index Cond": "(customer_id = c.customer_id)",
                "Plan Rows": 4,
                "Total Cost": 8.0,
            }
        ],
    }
    raw = _plan(_nested_loop(outer, inner))

    summary = parse_explain_json(raw)

    assert summary.cartesian_joins == ()


def test_true_cartesian_join_is_detected() -> None:
    outer = _seq_scan("customers", rows=500)
    inner = _seq_scan("orders", rows=500)
    raw = _plan(_nested_loop(outer, inner))

    summary = parse_explain_json(raw)

    assert len(summary.cartesian_joins) == 1
    join = summary.cartesian_joins[0]
    assert join.is_cartesian is True
    assert join.join_filter is None
    assert join.has_inner_join_predicate is False
    assert join.row_product == 250_000.0


def test_cartesian_row_product_boundary_is_strictly_greater_than_threshold() -> None:
    side = int(CARTESIAN_ROW_PRODUCT_THRESHOLD**0.5)
    outer = _seq_scan("a", rows=side)
    inner = _seq_scan("b", rows=side)
    raw = _plan(_nested_loop(outer, inner))

    summary = parse_explain_json(raw)

    assert summary.nested_loops[0].row_product == CARTESIAN_ROW_PRODUCT_THRESHOLD
    assert summary.cartesian_joins == ()


def test_recurses_through_sort_hash_and_nested_subplans() -> None:
    deep_cartesian = _nested_loop(
        _seq_scan("order_items", rows=1_000),
        _seq_scan("products", rows=1_000),
    )
    hash_join = {
        "Node Type": "Hash Join",
        "Plan Rows": 10_000,
        "Total Cost": 2_500.0,
        "Plans": [
            deep_cartesian,
            {
                "Node Type": "Hash",
                "Plan Rows": 5_000,
                "Total Cost": 150.0,
                "Plans": [_seq_scan("refunds", rows=5_000)],
            },
        ],
    }
    root = {
        "Node Type": "Sort",
        "Plan Rows": 200,
        "Total Cost": 3_000.0,
        "Plans": [hash_join],
    }

    summary = parse_explain_json(_plan(root))

    assert summary.root_node_type == "Sort"
    assert summary.max_plan_rows == 10_000.0
    assert [item.node_type for item in summary.sorts] == ["Sort"]
    assert summary.sorts[0].total_cost == 3_000.0
    assert [item.node_type for item in summary.hashes] == ["Hash"]
    assert summary.hashes[0].total_cost == 150.0
    assert len(summary.seq_scans) == 3
    assert len(summary.cartesian_joins) == 1
    assert summary.cartesian_joins[0].outer_node_type == "Seq Scan"
    assert summary.node_count == 7


def test_accepts_psycopg_decoded_json_and_json_text() -> None:
    plan = _plan(_seq_scan())
    decoded = parse_explain_json(plan)
    from_text = parse_explain_json(json.dumps(plan))
    wrapped = parse_explain_json([{"QUERY PLAN": plan}])

    assert decoded == from_text == wrapped


def test_plan_digest_is_deterministic_and_order_independent() -> None:
    first = _plan(
        {
            "Node Type": "Seq Scan",
            "Relation Name": "orders",
            "Plan Rows": 10,
            "Total Cost": 5.0,
        }
    )
    second = _plan(
        {
            "Total Cost": 5.0,
            "Plan Rows": 10,
            "Relation Name": "orders",
            "Node Type": "Seq Scan",
        }
    )

    assert parse_explain_json(first).plan_digest == parse_explain_json(second).plan_digest


def test_summary_to_dict_is_json_serializable() -> None:
    summary = parse_explain_json(
        _plan(_nested_loop(_seq_scan("a", rows=500), _seq_scan("b", rows=500)))
    )

    payload = summary.to_dict()

    assert json.loads(json.dumps(payload))["plan_digest"] == summary.plan_digest
    assert payload["cartesian_joins"][0]["row_product"] == 250_000.0


@pytest.mark.parametrize("raw", [None, "", "not json", [], [{}], {"no": "plan"}])
def test_invalid_explain_output_raises_value_error(raw: object) -> None:
    with pytest.raises(ValueError):
        parse_explain_json(raw)
