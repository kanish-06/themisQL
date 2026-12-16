"""Recursive parser for PostgreSQL ``EXPLAIN (FORMAT JSON)`` plans.

PostgreSQL returns the plan as a JSON array containing one object with a
``Plan`` tree. ``psycopg`` usually decodes the JSON column into Python objects,
but callers may also hand over the raw JSON text; both are accepted.

Cartesian-join detection follows PostgreSQL's join representation: an indexed
``Nested Loop`` normally has no ``Join Filter`` on the join node because the
join predicate is pushed into the inner child's ``Index Cond`` / ``Recheck
Cond`` / ``Filter``. A nested loop is only flagged as Cartesian when it has no
``Join Filter``, its inner subtree has none of those predicates, and the
estimated outer-times-inner row product exceeds the configured threshold.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from typing import Any

CARTESIAN_ROW_PRODUCT_THRESHOLD = 10_000

_PREDICATE_KEYS = ("Index Cond", "Recheck Cond", "Filter")


@dataclass(frozen=True, slots=True)
class SeqScanFinding:
    """One sequential scan node in the plan tree."""

    relation: str
    plan_rows: float
    total_cost: float
    has_filter: bool
    filter_condition: str | None = None


@dataclass(frozen=True, slots=True)
class NestedLoopFinding:
    """One nested-loop join node, including Cartesian and fan-out signals."""

    outer_rows: float
    inner_rows: float
    outer_node_type: str
    inner_node_type: str
    join_filter: str | None
    has_inner_join_predicate: bool
    row_product: float
    is_cartesian: bool


@dataclass(frozen=True, slots=True)
class SortHashFinding:
    """One ``Sort`` or ``Hash`` node."""

    node_type: str
    plan_rows: float
    total_cost: float


@dataclass(frozen=True, slots=True)
class ExplainSummary:
    """Structured facts extracted from one EXPLAIN JSON plan tree."""

    root_node_type: str
    root_total_cost: float
    root_plan_rows: float
    max_plan_rows: float
    max_scan_rows: float
    seq_scans: tuple[SeqScanFinding, ...] = ()
    nested_loops: tuple[NestedLoopFinding, ...] = ()
    cartesian_joins: tuple[NestedLoopFinding, ...] = ()
    sorts: tuple[SortHashFinding, ...] = ()
    hashes: tuple[SortHashFinding, ...] = ()
    node_count: int = 0
    plan_digest: str = ""

    def to_dict(self) -> dict[str, Any]:
        """Return a JSON-serializable representation for audit persistence."""

        return {
            "root_node_type": self.root_node_type,
            "root_total_cost": self.root_total_cost,
            "root_plan_rows": self.root_plan_rows,
            "max_plan_rows": self.max_plan_rows,
            "max_scan_rows": self.max_scan_rows,
            "seq_scans": [
                {
                    "relation": item.relation,
                    "plan_rows": item.plan_rows,
                    "total_cost": item.total_cost,
                    "has_filter": item.has_filter,
                    "filter_condition": item.filter_condition,
                }
                for item in self.seq_scans
            ],
            "nested_loops": [
                {
                    "outer_rows": item.outer_rows,
                    "inner_rows": item.inner_rows,
                    "outer_node_type": item.outer_node_type,
                    "inner_node_type": item.inner_node_type,
                    "join_filter": item.join_filter,
                    "has_inner_join_predicate": item.has_inner_join_predicate,
                    "row_product": item.row_product,
                    "is_cartesian": item.is_cartesian,
                }
                for item in self.nested_loops
            ],
            "cartesian_joins": [
                {
                    "outer_rows": item.outer_rows,
                    "inner_rows": item.inner_rows,
                    "outer_node_type": item.outer_node_type,
                    "inner_node_type": item.inner_node_type,
                    "join_filter": item.join_filter,
                    "has_inner_join_predicate": item.has_inner_join_predicate,
                    "row_product": item.row_product,
                    "is_cartesian": item.is_cartesian,
                }
                for item in self.cartesian_joins
            ],
            "sorts": [
                {
                    "node_type": item.node_type,
                    "plan_rows": item.plan_rows,
                    "total_cost": item.total_cost,
                }
                for item in self.sorts
            ],
            "hashes": [
                {
                    "node_type": item.node_type,
                    "plan_rows": item.plan_rows,
                    "total_cost": item.total_cost,
                }
                for item in self.hashes
            ],
            "node_count": self.node_count,
            "plan_digest": self.plan_digest,
        }


def parse_explain_json(raw: Any) -> ExplainSummary:
    """Parse ``EXPLAIN (FORMAT JSON)`` output into an :class:`ExplainSummary`.

    ``raw`` may be the decoded JSON array (what ``psycopg`` returns), raw JSON
    text, or a single-element row wrapper. Raises ``ValueError`` when the plan
    shape is not recognized.
    """

    plan_root = _extract_plan_root(raw)
    seq_scans: list[SeqScanFinding] = []
    nested_loops: list[NestedLoopFinding] = []
    cartesian_joins: list[NestedLoopFinding] = []
    sorts: list[SortHashFinding] = []
    hashes: list[SortHashFinding] = []
    plan_rows_values: list[float] = []
    scan_rows_values: list[float] = []
    node_count = 0

    def _walk(node: dict[str, Any]) -> None:
        nonlocal node_count
        node_count += 1
        node_type = str(node.get("Node Type", ""))
        plan_rows = _as_float(node.get("Plan Rows"))
        total_cost = _as_float(node.get("Total Cost"))
        plan_rows_values.append(plan_rows)
        if node_type.endswith("Scan"):
            scan_rows_values.append(plan_rows)

        if node_type == "Seq Scan":
            filter_condition = _optional_text(node.get("Filter"))
            seq_scans.append(
                SeqScanFinding(
                    relation=str(node.get("Relation Name") or ""),
                    plan_rows=plan_rows,
                    total_cost=total_cost,
                    has_filter=filter_condition is not None,
                    filter_condition=filter_condition,
                )
            )
        elif node_type == "Sort":
            sorts.append(
                SortHashFinding(
                    node_type=node_type,
                    plan_rows=plan_rows,
                    total_cost=total_cost,
                )
            )
        elif node_type == "Hash":
            hashes.append(
                SortHashFinding(
                    node_type=node_type,
                    plan_rows=plan_rows,
                    total_cost=total_cost,
                )
            )
        elif node_type == "Nested Loop":
            children = _children(node)
            outer = children[0] if len(children) > 0 else {}
            inner = children[1] if len(children) > 1 else {}
            outer_rows = _as_float(outer.get("Plan Rows"))
            inner_rows = _as_float(inner.get("Plan Rows"))
            join_filter = _optional_text(node.get("Join Filter"))
            inner_has_predicate = _subtree_has_join_predicate(inner)
            row_product = outer_rows * inner_rows
            is_cartesian = (
                join_filter is None
                and not inner_has_predicate
                and row_product > CARTESIAN_ROW_PRODUCT_THRESHOLD
            )
            finding = NestedLoopFinding(
                outer_rows=outer_rows,
                inner_rows=inner_rows,
                outer_node_type=str(outer.get("Node Type", "")),
                inner_node_type=str(inner.get("Node Type", "")),
                join_filter=join_filter,
                has_inner_join_predicate=inner_has_predicate,
                row_product=row_product,
                is_cartesian=is_cartesian,
            )
            nested_loops.append(finding)
            if is_cartesian:
                cartesian_joins.append(finding)

        for child in _children(node):
            _walk(child)

    _walk(plan_root)

    return ExplainSummary(
        root_node_type=str(plan_root.get("Node Type", "")),
        root_total_cost=_as_float(plan_root.get("Total Cost")),
        root_plan_rows=_as_float(plan_root.get("Plan Rows")),
        max_plan_rows=max(plan_rows_values, default=0.0),
        max_scan_rows=max(scan_rows_values, default=0.0),
        seq_scans=tuple(seq_scans),
        nested_loops=tuple(nested_loops),
        cartesian_joins=tuple(cartesian_joins),
        sorts=tuple(sorts),
        hashes=tuple(hashes),
        node_count=node_count,
        plan_digest=_plan_digest(plan_root),
    )


def _extract_plan_root(raw: Any) -> dict[str, Any]:
    data = raw
    if isinstance(data, (str, bytes, bytearray)):
        try:
            data = json.loads(data)
        except (TypeError, ValueError) as exc:
            raise ValueError("EXPLAIN output is not valid JSON") from exc
    # Unwrap row-like wrappers such as [{"QUERY PLAN": [...]}] or [[...]].
    while isinstance(data, tuple):
        data = list(data)
    while isinstance(data, list) and len(data) == 1:
        item = data[0]
        if isinstance(item, dict) and "QUERY PLAN" in item:
            data = item["QUERY PLAN"]
            continue
        if isinstance(item, list):
            data = item
            continue
        break
    if isinstance(data, dict) and "QUERY PLAN" in data:
        data = data["QUERY PLAN"]
    if isinstance(data, dict) and "Plan" in data:
        data = [data]
    if not isinstance(data, list) or not data or not isinstance(data[0], dict):
        raise ValueError("EXPLAIN output does not contain a plan object")
    entry = data[0]
    plan = entry.get("Plan") if "Plan" in entry else None
    if not isinstance(plan, dict):
        raise ValueError("EXPLAIN output is missing the root Plan object")
    return plan


def _children(node: dict[str, Any]) -> list[dict[str, Any]]:
    children = node.get("Plans")
    if not isinstance(children, list):
        return []
    return [child for child in children if isinstance(child, dict)]


def _subtree_has_join_predicate(node: dict[str, Any]) -> bool:
    if not node:
        return False
    for key in _PREDICATE_KEYS:
        if _optional_text(node.get(key)) is not None:
            return True
    return any(_subtree_has_join_predicate(child) for child in _children(node))


def _optional_text(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _as_float(value: Any) -> float:
    if value is None:
        return 0.0
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0


def _plan_digest(plan_root: dict[str, Any]) -> str:
    canonical = json.dumps(
        plan_root,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        default=str,
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()
