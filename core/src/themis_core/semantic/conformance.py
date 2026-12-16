"""AST Conformance Checker using sqlglot (M5).

Validates generated SQL against bound metric rules:
- Required filters (canonical_filters) appear in the query
- Default exclusions (e.g., is_test = false) are respected
- Expected metric expressions/tables are used
- Join grain is consistent

Emits structured conformance failures classified as POLICY_SCOPE for repair loop integration.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from enum import StrEnum
from typing import Any

import sqlglot
from sqlglot import exp

from themis_core.orchestration.failures import Failure, FailureClass, failure_for_class
from themis_core.schema import SchemaSnapshot
from themis_core.semantic.models import MetricBindings


class ConformanceCheck(StrEnum):
    """Individual conformance check results."""

    PASSED = "passed"
    FAILED = "failed"
    SKIPPED = "skipped"


@dataclass(frozen=True, slots=True)
class ConformanceResult:
    """Result of a single conformance check."""

    check_name: str
    status: ConformanceCheck
    message: str
    details: dict[str, Any] = None  # type: ignore[assignment]

    def __post_init__(self) -> None:
        if self.details is None:
            object.__setattr__(self, "details", {})


@dataclass(frozen=True, slots=True)
class ConformanceReport:
    """Full conformance report for a generated query."""

    results: tuple[ConformanceResult, ...]
    passed: int
    failed: int

    def has_failures(self) -> bool:
        return self.failed > 0

    def failure_messages(self) -> list[str]:
        return [r.message for r in self.results if r.status is ConformanceCheck.FAILED]


def _parse_sql(sql: str) -> exp.Expression | None:
    """Parse SQL with sqlglot Postgres dialect."""
    try:
        result = sqlglot.parse_one(sql, dialect="postgres")
        return result if isinstance(result, exp.Expression) else None
    except Exception:
        return None


def _find_where_clauses(ast: exp.Expression) -> list[exp.Where]:
    """Find all WHERE clauses in the AST (including in CTEs and subqueries)."""
    where_clauses: list[exp.Where] = []
    for node in ast.walk():
        if isinstance(node, exp.Where):
            where_clauses.append(node)
    return where_clauses


def _find_join_conditions(ast: exp.Expression) -> list[exp.Condition]:
    """Find all JOIN ON conditions in the AST."""
    conditions: list[exp.Condition] = []
    for node in ast.walk():
        if isinstance(node, exp.Join) and node.args.get("on"):
            conditions.append(node.args["on"])
    return conditions


def _extract_table_aliases(ast: exp.Expression) -> dict[str, str]:
    """Extract table alias -> table name mappings from FROM and JOIN clauses.

    Returns a dict mapping alias (lowercase) to table name (lowercase).
    """
    alias_map: dict[str, str] = {}
    for node in ast.walk():
        if isinstance(node, exp.Table):
            table_name = node.name.lower() if node.name else ""
            alias = node.alias.lower() if node.alias else ""
            if table_name and alias:
                alias_map[alias] = table_name
            elif table_name and not alias:
                # Table with no alias - can be referenced by table name
                alias_map[table_name] = table_name
    return alias_map


def _split_and_conditions(
    expr: exp.Expression | exp.Condition,
) -> list[exp.Expression | exp.Condition]:
    """Recursively split AND conditions into individual predicates."""
    if isinstance(expr, exp.And):
        return _split_and_conditions(expr.this) + _split_and_conditions(expr.expression)
    return [expr]


def _extract_predicates(ast: exp.Expression) -> set[str]:
    """Extract all predicate SQL strings from WHERE and JOIN ON clauses."""
    predicates: set[str] = set()
    for where in _find_where_clauses(ast):
        # Split AND conditions into individual predicates
        for cond in _split_and_conditions(where.this):
            predicates.add(cond.sql(dialect="postgres"))
    for join_cond in _find_join_conditions(ast):
        for cond in _split_and_conditions(join_cond):
            predicates.add(cond.sql(dialect="postgres"))
    return predicates


def _normalize_predicate(pred: str) -> str:
    """Normalize a predicate for comparison (remove extra whitespace, standardize)."""
    # Remove extra whitespace, standardize operators
    normalized = " ".join(pred.split())
    # Normalize IN lists
    normalized = normalized.replace("IN (", "IN(")
    normalized = normalized.replace(", ", ",")
    return normalized


def _conditions_equivalent(cond1: str, cond2: str) -> bool:
    """Check if two conditions are semantically equivalent (boolean logic)."""
    c1 = cond1.upper().strip()
    c2 = cond2.upper().strip()

    # False/zero equivalences
    false_equiv = {"= FALSE", "= 0", "IS FALSE", "= 'F'", "= 'FALSE'"}
    true_equiv = {"= TRUE", "= 1", "IS TRUE", "= 'T'", "= 'TRUE'"}

    if c1 in false_equiv and c2 in false_equiv:
        return True
    if c1 in true_equiv and c2 in true_equiv:
        return True

    # NOT column equiv
    if c1 == "IS FALSE" and c2.startswith("NOT "):
        return True
    return bool(c2 == "IS FALSE" and c1.startswith("NOT "))


def _extract_column_condition(pred: str) -> tuple[str, str, str] | None:
    """Extract (table_alias, column, operator_value) from a simple predicate.

    Returns None if the predicate is too complex to parse simply.
    Table alias may be empty string if not present.
    """
    import re

    pred = pred.strip()

    # Handle NOT column (with or without table alias)
    not_match = re.match(r"NOT\s+(?:(\w+)\.)?(\w+)", pred, re.IGNORECASE)
    if not_match:
        table_alias = not_match.group(1) or ""
        return (table_alias, not_match.group(2), "IS FALSE")

    # Handle alias.column OP value (with or without table alias)
    op_match = re.match(
        r"(?:(\w+)\.)?(\w+)\s+(IN|NOT IN|[=<>!]+|LIKE|ILIKE)\s*(.+)", pred, re.IGNORECASE
    )
    if op_match:
        table_alias = op_match.group(1) or ""
        return (table_alias, op_match.group(2), op_match.group(3) + " " + op_match.group(4))

    # Handle alias.column = value (with possible spaces)
    eq_match = re.match(r"(?:(\w+)\.)?(\w+)\s*=\s*(.+)", pred)
    if eq_match:
        table_alias = eq_match.group(1) or ""
        return (table_alias, eq_match.group(2), "= " + eq_match.group(3))

    return None


def _predicate_contains_required(
    predicates: set[str],
    required: str,
    alias_map: dict[str, str] | None = None,
) -> bool:
    """Check if any predicate satisfies the required filter.

    Matches on column name and condition. Uses alias_map to resolve table aliases.
    """
    # Try to parse the required filter
    req_parsed = _extract_column_condition(required)
    if req_parsed is None:
        # Fall back to string matching for complex predicates
        required_norm = _normalize_predicate(required)
        for pred in predicates:
            pred_norm = _normalize_predicate(pred)
            if required_norm == pred_norm:
                return True
            if required_norm in pred_norm:
                idx = pred_norm.find(required_norm)
                if idx == 0 or pred_norm[idx - 1] in (" ", "(", "A", "O"):
                    end_idx = idx + len(required_norm)
                    if end_idx == len(pred_norm) or pred_norm[end_idx] in (" ", ")", "A", "O"):
                        return True
        return False

    req_table_alias, req_column, req_condition = req_parsed

    # Check each predicate in the query
    for pred in predicates:
        pred_parsed = _extract_column_condition(pred)
        if pred_parsed is None:
            continue
        pred_table_alias, pred_column, pred_condition = pred_parsed

        # Match on column name
        if req_column.lower() != pred_column.lower():
            continue

        # Resolve table aliases using alias_map
        req_table_resolved = req_table_alias.lower() if req_table_alias else ""
        pred_table_resolved = pred_table_alias.lower() if pred_table_alias else ""

        if alias_map:
            # Resolve required table alias if it's an alias
            if req_table_alias and req_table_alias.lower() in alias_map:
                req_table_resolved = alias_map[req_table_alias.lower()]
            # Resolve predicate table alias if it's an alias
            if pred_table_alias and pred_table_alias.lower() in alias_map:
                pred_table_resolved = alias_map[pred_table_alias.lower()]

        # Check table compatibility
        if req_table_resolved and pred_table_resolved:
            # Both have resolved tables - must match
            if req_table_resolved != pred_table_resolved:
                continue  # Different tables - don't match
        elif req_table_resolved and not pred_table_resolved:
            # Required has table, predicate is unqualified - allow match
            pass
        elif not req_table_resolved and pred_table_resolved:
            # Required is unqualified, predicate has table - allow match
            pass

        # Check if condition matches
        # For IN clauses, check if the values match
        if "IN" in req_condition.upper() and "IN" in pred_condition.upper():
            # Extract values from IN clause
            req_vals = re.search(r"IN\s*\((.+)\)", req_condition, re.IGNORECASE)
            pred_vals = re.search(r"IN\s*\((.+)\)", pred_condition, re.IGNORECASE)
            if req_vals and pred_vals:
                req_val_set = set(v.strip().strip("'\"") for v in req_vals.group(1).split(","))
                pred_val_set = set(v.strip().strip("'\"") for v in pred_vals.group(1).split(","))
                if req_val_set == pred_val_set:
                    return True
        # For equality/boolean checks
        elif (
            req_condition.upper() in pred_condition.upper()
            or pred_condition.upper() in req_condition.upper()
        ) or _conditions_equivalent(req_condition, pred_condition):
            return True

    return False


def _check_required_filters(
    ast: exp.Expression,
    bindings: MetricBindings,
) -> ConformanceResult:
    """Verify all required filters from matched metrics appear in the query."""
    predicates = _extract_predicates(ast)
    alias_map = _extract_table_aliases(ast)
    missing: list[str] = []

    for req_filter in bindings.required_filters:
        if not _predicate_contains_required(predicates, req_filter, alias_map):
            missing.append(req_filter)

    if missing:
        return ConformanceResult(
            check_name="required_filters",
            status=ConformanceCheck.FAILED,
            message=f"Missing required filters: {', '.join(missing)}",
            details={"missing": missing, "found_predicates": list(predicates)},
        )
    return ConformanceResult(
        check_name="required_filters",
        status=ConformanceCheck.PASSED,
        message="All required filters present",
        details={"checked": list(bindings.required_filters)},
    )


def _check_default_exclusions(
    ast: exp.Expression,
    bindings: MetricBindings,
    snapshot: SchemaSnapshot,
) -> ConformanceResult:
    """Verify default exclusions (e.g., is_test = false) are applied for referenced tables.

    Only checks exclusions for tables that are referenced in the query AND have the column.
    """
    predicates = _extract_predicates(ast)

    # Extract referenced tables from the query
    referenced_tables: set[str] = set()
    for node in ast.walk():
        if isinstance(node, exp.Table):
            table_name = node.name
            if table_name:
                referenced_tables.add(table_name.lower())

    # Build column lookup from snapshot
    table_columns: dict[str, set[str]] = {}
    for view in snapshot.views:
        table_columns[view.name.lower()] = {col.name.lower() for col in view.columns}

    alias_map = _extract_table_aliases(ast)
    missing: list[str] = []

    for exclusion in bindings.default_exclusions:
        # Parse exclusion to get table name
        exclusion_parsed = _extract_column_condition(exclusion)
        if exclusion_parsed is None:
            # Can't parse, check anyway
            if not _predicate_contains_required(predicates, exclusion, alias_map):
                missing.append(exclusion)
            continue

        excl_table, excl_column, _excl_condition = exclusion_parsed
        # Resolve table alias
        excl_table_resolved = excl_table.lower() if excl_table else ""
        if excl_table and excl_table.lower() in alias_map:
            excl_table_resolved = alias_map[excl_table.lower()]

        # Only check exclusion if the table is referenced in the query
        if excl_table_resolved and excl_table_resolved not in referenced_tables:
            continue  # Skip exclusion for tables not in query

        # Only check exclusion if the table actually has the column
        if (
            excl_table_resolved
            and excl_table_resolved in table_columns
            and excl_column.lower() not in table_columns[excl_table_resolved]
        ):
            continue  # Table doesn't have this column, skip

        if not _predicate_contains_required(predicates, exclusion, alias_map):
            missing.append(exclusion)

    if missing:
        return ConformanceResult(
            check_name="default_exclusions",
            status=ConformanceCheck.FAILED,
            message=f"Missing default exclusions: {', '.join(missing)}",
            details={"missing": missing, "found_predicates": list(predicates)},
        )
    return ConformanceResult(
        check_name="default_exclusions",
        status=ConformanceCheck.PASSED,
        message="All default exclusions present for referenced tables",
        details={"checked": list(bindings.default_exclusions)},
    )


def _check_metric_tables(
    ast: exp.Expression,
    bindings: MetricBindings,
    snapshot: SchemaSnapshot,
) -> ConformanceResult:
    """Verify that all tables referenced in the query exist in the schema.

    This is a validity check, not a completeness check - the query may not need
    all tables from the metric definition. CTE aliases are excluded as they
    are not real schema tables.
    """
    # Extract all table references from the AST
    referenced_tables: set[str] = set()
    for node in ast.walk():
        if isinstance(node, exp.Table):
            table_name = node.name
            if table_name:
                referenced_tables.add(table_name.lower())

    # Collect CTE aliases to exclude them from schema validation
    cte_aliases: set[str] = set()
    for cte in ast.find_all(exp.CTE):
        cte_aliases.add(cte.alias.lower())

    # Verify each referenced table (excluding CTE aliases) exists in schema
    invalid_tables: list[str] = []
    snapshot_table_names = {v.name.lower() for v in snapshot.views}
    for ref_table in referenced_tables:
        if ref_table in cte_aliases:
            continue  # CTE aliases are not schema tables
        if ref_table not in snapshot_table_names:
            invalid_tables.append(ref_table)

    if invalid_tables:
        return ConformanceResult(
            check_name="metric_tables",
            status=ConformanceCheck.FAILED,
            message=f"Referenced tables not found in schema: {', '.join(invalid_tables)}",
            details={"invalid": invalid_tables, "referenced": list(referenced_tables)},
        )
    return ConformanceResult(
        check_name="metric_tables",
        status=ConformanceCheck.PASSED,
        message="All referenced tables exist in schema",
        details={"referenced": list(referenced_tables)},
    )


def _check_join_grain(
    ast: exp.Expression,
    bindings: MetricBindings,
) -> ConformanceResult:
    """Verify join grain is consistent with metric expectations (advisory).

    This check is complex and best-effort. For now, it only verifies basic structure
    and returns SKIPPED for grains where GROUP BY analysis is ambiguous.
    """
    if not bindings.join_grain:
        return ConformanceResult(
            check_name="join_grain",
            status=ConformanceCheck.SKIPPED,
            message="No join grain specified in bindings",
        )

    # For order_item and refund grains, GROUP BY is typically not needed
    # (they're the finest grain). For other grains, GROUP BY is expected
    # unless using COUNT(DISTINCT) which implicitly groups.
    group_bys = list(ast.find_all(exp.Group))
    has_count_distinct = any(
        isinstance(node, exp.Count) and isinstance(node.this, exp.Distinct) for node in ast.walk()
    )

    # Skip check for grains where GROUP BY is optional/ambiguous
    if bindings.join_grain in ("customer", "subscription", "product", "category", "plan"):
        if has_count_distinct:
            msg = f"COUNT(DISTINCT) used for grain '{bindings.join_grain}'; GROUP BY check skipped"
            return ConformanceResult(
                check_name="join_grain",
                status=ConformanceCheck.SKIPPED,
                message=msg,
                details={"expected_grain": bindings.join_grain, "has_count_distinct": True},
            )
        if not group_bys:
            return ConformanceResult(
                check_name="join_grain",
                status=ConformanceCheck.FAILED,
                message=f"Expected GROUP BY for grain '{bindings.join_grain}' but none found",
                details={"expected_grain": bindings.join_grain},
            )

    return ConformanceResult(
        check_name="join_grain",
        status=ConformanceCheck.PASSED,
        message="Join grain check passed (basic)",
        details={"expected_grain": bindings.join_grain, "group_bys_found": len(group_bys)},
    )


def check_conformance(
    sql: str,
    bindings: MetricBindings,
    snapshot: SchemaSnapshot,
) -> ConformanceReport:
    """Run all conformance checks on generated SQL.

    Returns a ConformanceReport. If any check fails, the caller should
    convert to a Failure with FailureClass.POLICY_SCOPE for the repair loop.
    """
    ast = _parse_sql(sql)
    if ast is None:
        return ConformanceReport(
            results=(
                ConformanceResult(
                    check_name="parse",
                    status=ConformanceCheck.FAILED,
                    message="Failed to parse SQL for conformance check",
                ),
            ),
            passed=0,
            failed=1,
        )

    results = [
        _check_required_filters(ast, bindings),
        _check_default_exclusions(ast, bindings, snapshot),
        _check_metric_tables(ast, bindings, snapshot),
        _check_join_grain(ast, bindings),
    ]

    passed = sum(1 for r in results if r.status is ConformanceCheck.PASSED)
    failed = sum(1 for r in results if r.status is ConformanceCheck.FAILED)

    return ConformanceReport(
        results=tuple(results),
        passed=passed,
        failed=failed,
    )


def conformance_to_failure(report: ConformanceReport) -> Failure | None:
    """Convert a failed conformance report to a Failure for the repair loop.

    Returns None if report has no failures.
    """
    if not report.has_failures():
        return None

    messages = report.failure_messages()
    combined = "; ".join(messages)
    return failure_for_class(
        FailureClass.POLICY_SCOPE,
        f"Conformance violation: {combined}",
        error_code="conformance_violation",
    )
