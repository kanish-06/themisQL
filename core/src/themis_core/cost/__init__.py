"""Deterministic PostgreSQL cost-plan analysis and gating (M6).

The package parses ``EXPLAIN (FORMAT JSON)`` output and classifies plans as
green, yellow or red using explicit, configurable thresholds. It never runs
``ANALYZE`` and never executes the query being inspected.
"""

from themis_core.cost.plan import (
    CARTESIAN_ROW_PRODUCT_THRESHOLD,
    ExplainSummary,
    NestedLoopFinding,
    SeqScanFinding,
    SortHashFinding,
    parse_explain_json,
)
from themis_core.cost.rules import (
    DEFAULT_EXPENSIVE_NODE_COST,
    DEFAULT_MAX_ESTIMATED_ROWS,
    DEFAULT_MAX_SEQ_SCAN_ROWS,
    DEFAULT_MAX_TOTAL_COST,
    DEFAULT_YELLOW_COST_RATIO,
    CostThresholds,
    CostVerdict,
    PlanClassification,
    classify_plan,
)

__all__ = [
    "CARTESIAN_ROW_PRODUCT_THRESHOLD",
    "DEFAULT_EXPENSIVE_NODE_COST",
    "DEFAULT_MAX_ESTIMATED_ROWS",
    "DEFAULT_MAX_SEQ_SCAN_ROWS",
    "DEFAULT_MAX_TOTAL_COST",
    "DEFAULT_YELLOW_COST_RATIO",
    "CostThresholds",
    "CostVerdict",
    "ExplainSummary",
    "NestedLoopFinding",
    "PlanClassification",
    "SeqScanFinding",
    "SortHashFinding",
    "classify_plan",
    "parse_explain_json",
]
