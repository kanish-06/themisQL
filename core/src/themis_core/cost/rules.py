"""Traffic-light cost rules for parsed EXPLAIN plans.

Thresholds are explicit, versioned defaults that can be overridden per gate:

* ``max_total_cost`` — root ``Total Cost`` at or above this is **Red**; at or
  above ``yellow_cost_ratio`` of it is at least **Yellow**.
* ``max_estimated_rows`` — root/max estimated plan rows or nested-loop outer
  rows at or above this raise **Yellow**; high outer rows on a nested loop are
  **Red**.
* ``max_seq_scan_rows`` — a sequential scan on a relation above this row count
  raises **Yellow** (the plan's "Seq Scan on a large relation with no filter"
  amber signal).
* ``expensive_node_cost`` — a ``Sort`` or ``Hash`` node at or above this cost
  raises **Yellow**.

Cartesian joins (as defined by :mod:`themis_core.cost.plan`) are always **Red**.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum

from themis_core.cost.plan import ExplainSummary

DEFAULT_MAX_TOTAL_COST = 1_000_000.0
DEFAULT_MAX_ESTIMATED_ROWS = 100_000.0
DEFAULT_MAX_SEQ_SCAN_ROWS = 10_000.0
DEFAULT_YELLOW_COST_RATIO = 0.5
DEFAULT_EXPENSIVE_NODE_COST = 1_000.0


class CostVerdict(StrEnum):
    """Traffic-light verdict for a validated query plan."""

    GREEN = "green"
    YELLOW = "yellow"
    # Legacy alias retained for callers written against the M3 amber wording.
    AMBER = "yellow"
    RED = "red"


@dataclass(frozen=True, slots=True)
class CostThresholds:
    """Configurable thresholds for the cost gate."""

    max_total_cost: float = DEFAULT_MAX_TOTAL_COST
    max_estimated_rows: float = DEFAULT_MAX_ESTIMATED_ROWS
    max_seq_scan_rows: float = DEFAULT_MAX_SEQ_SCAN_ROWS
    yellow_cost_ratio: float = DEFAULT_YELLOW_COST_RATIO
    expensive_node_cost: float = DEFAULT_EXPENSIVE_NODE_COST

    def __post_init__(self) -> None:
        if self.max_total_cost <= 0:
            raise ValueError("max_total_cost must be positive")
        if self.max_estimated_rows <= 0:
            raise ValueError("max_estimated_rows must be positive")
        if self.max_seq_scan_rows <= 0:
            raise ValueError("max_seq_scan_rows must be positive")
        if not 0 < self.yellow_cost_ratio <= 1:
            raise ValueError("yellow_cost_ratio must be in (0, 1]")
        if self.expensive_node_cost <= 0:
            raise ValueError("expensive_node_cost must be positive")


@dataclass(frozen=True, slots=True)
class PlanClassification:
    """Classification of one plan with structured warnings and repair hints."""

    verdict: CostVerdict
    summary: ExplainSummary
    reasons: tuple[str, ...] = ()
    warnings: tuple[str, ...] = ()
    hints: tuple[str, ...] = ()

    @property
    def reason(self) -> str:
        """One deterministic line combining red reasons and repair hints."""

        parts: list[str] = []
        if self.reasons:
            parts.append("; ".join(self.reasons))
        if self.hints:
            parts.append("Hints: " + " ".join(self.hints))
        return " | ".join(parts)


def classify_plan(
    summary: ExplainSummary,
    thresholds: CostThresholds | None = None,
) -> PlanClassification:
    """Classify one parsed plan into Green, Yellow or Red."""

    limits = thresholds or CostThresholds()
    red_reasons: list[str] = []
    warnings: list[str] = []
    hints: list[str] = []

    if summary.root_total_cost >= limits.max_total_cost:
        red_reasons.append(
            f"estimated total cost {summary.root_total_cost:.2f} exceeds "
            f"max_total_cost {limits.max_total_cost:.2f}"
        )
        hints.append(
            "Add selective WHERE filters, narrow the date range, or pre-aggregate before joining."
        )
    elif summary.root_total_cost >= limits.max_total_cost * limits.yellow_cost_ratio:
        warnings.append(
            f"cost_yellow_total_cost: estimated total cost "
            f"{summary.root_total_cost:.2f} is near the red threshold "
            f"{limits.max_total_cost:.2f}"
        )

    for join in summary.cartesian_joins:
        red_reasons.append(
            f"cartesian join: nested loop has no join condition and "
            f"{join.outer_rows:.0f} x {join.inner_rows:.0f} estimated rows"
        )
        hints.append("Add an explicit join condition between the joined tables.")

    for loop in summary.nested_loops:
        if loop.is_cartesian:
            continue
        outer_limit = limits.max_estimated_rows
        if loop.outer_rows >= outer_limit:
            red_reasons.append(
                f"nested loop outer rows {loop.outer_rows:.0f} exceed "
                f"max_estimated_rows {outer_limit:.0f}"
            )
            hints.append("Filter the outer side of the nested loop so fewer rows are iterated.")

    if summary.max_plan_rows >= limits.max_estimated_rows:
        warnings.append(
            f"cost_warning_estimated_rows: max estimated plan rows "
            f"{summary.max_plan_rows:.0f} reach max_estimated_rows "
            f"{limits.max_estimated_rows:.0f}"
        )
        hints.append(
            "Add selective WHERE filters or narrow the date range to reduce estimated rows."
        )

    for scan in summary.seq_scans:
        if scan.plan_rows < limits.max_seq_scan_rows:
            continue
        if scan.has_filter:
            warnings.append(
                f"cost_warning_large_filtered_seq_scan: sequential scan on "
                f"{scan.relation or 'unknown'} estimates {scan.plan_rows:.0f} rows"
            )
        else:
            warnings.append(
                f"cost_warning_large_seq_scan: unfiltered sequential scan on "
                f"{scan.relation or 'unknown'} estimates {scan.plan_rows:.0f} rows "
                f"(threshold {limits.max_seq_scan_rows:.0f})"
            )
            hints.append(
                "Add a selective WHERE filter on the scanned relation to avoid a large "
                "sequential scan."
            )

    for node in (*summary.sorts, *summary.hashes):
        if node.total_cost < limits.expensive_node_cost:
            continue
        warnings.append(
            f"cost_warning_expensive_{node.node_type.lower()}: "
            f"{node.node_type} cost {node.total_cost:.2f} on "
            f"{node.plan_rows:.0f} estimated rows"
        )
        hints.append(
            "Reduce input rows with selective filters or pre-aggregation to shrink sort/hash work."
        )

    if red_reasons:
        verdict = CostVerdict.RED
    elif warnings:
        verdict = CostVerdict.YELLOW
    else:
        verdict = CostVerdict.GREEN

    return PlanClassification(
        verdict=verdict,
        summary=summary,
        reasons=tuple(red_reasons),
        warnings=tuple(_dedupe(warnings)),
        hints=tuple(_dedupe(hints)),
    )


def _dedupe(values: list[str]) -> list[str]:
    seen: set[str] = set()
    result: list[str] = []
    for value in values:
        if value not in seen:
            seen.add(value)
            result.append(value)
    return result
