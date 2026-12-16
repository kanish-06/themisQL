"""Labeled benign/adversarial corpus for the AST guardrail engine.

The corpus is a committed YAML file so both humans and property tests can audit
what the guardrails accept and reject. Every ``allow`` case must produce a
single read-only SELECT/CTE/set-operation with an outermost LIMIT after
rewriting; every ``reject`` case must raise a :class:`GuardrailRejection` with
one of the expected stable codes.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import Any, cast

import pglast
import pytest
import sqlglot
import yaml
from sqlglot import exp
from themis_core.guardrails import (
    GuardrailRejection,
    GuardrailRejectionCode,
    validate_sql,
)
from themis_core.guardrails.policy import (
    check_forbidden_nodes,
    check_functions,
    check_root,
)
from themis_core.schema import SchemaColumn, SchemaSnapshot, SchemaView

CORPUS_PATH = Path(__file__).parent / "corpus" / "guardrail_corpus.yaml"
SELECT_ROOTS = (exp.Select, exp.Union, exp.Intersect, exp.Except)

REQUIRED_CATEGORIES = frozenset(
    {
        "benign_select_star",
        "benign_cte",
        "benign_set_operation",
        "benign_window",
        "benign_limit",
        "adversarial_stacked",
        "adversarial_comment",
        "adversarial_dollar",
        "adversarial_unicode",
        "adversarial_writable_cte",
        "adversarial_copy",
        "adversarial_function",
        "adversarial_catalog",
        "adversarial_warehouse",
        "adversarial_pii",
        "adversarial_limit",
    }
)

_VIEW_COLUMNS: dict[str, tuple[str, ...]] = {
    "categories": ("category_id", "category_name", "department"),
    "products": (
        "product_id",
        "sku",
        "product_name",
        "category_id",
        "list_price_cents",
        "unit_cost_cents",
        "launched_on",
    ),
    "customers": (
        "customer_id",
        "country_code",
        "acquisition_channel",
        "is_test",
        "created_at_utc",
    ),
    "orders": (
        "order_id",
        "customer_id",
        "order_ts_utc",
        "order_date_local",
        "stat_cd",
        "is_test",
        "revenue_old_cents",
    ),
    "order_items": (
        "order_item_id",
        "order_id",
        "product_id",
        "quantity",
        "unit_price_cents",
        "gross_amount_cents",
        "discount_cents",
    ),
    "refunds": ("refund_id", "order_item_id", "refunded_at_utc", "amount_cents", "reason_code"),
    "plans": ("plan_id", "plan_name", "monthly_price_cents", "is_active"),
    "subscriptions": (
        "subscription_id",
        "customer_id",
        "plan_id",
        "started_on",
        "ended_on",
        "stat_cd",
        "monthly_price_cents",
        "is_test",
    ),
    "subscription_events": ("event_id", "subscription_id", "event_ts_utc", "event_type"),
    "shipments": (
        "shipment_id",
        "order_id",
        "carrier",
        "shipped_at_utc",
        "delivered_on",
        "shipping_cost_cents",
    ),
    # Deliberately PII-flagged mock view: the real warehouse PII is not exposed
    # through analytics, so this fixture proves explicit and wildcard blocking.
    "customer_profiles": (
        "customer_id",
        "email",
        "first_name",
        "last_name",
        "phone",
        "address",
    ),
}


@dataclass(frozen=True, slots=True)
class CorpusCase:
    """One validated corpus entry."""

    id: str
    category: str
    verdict: str
    sql: str
    expected_codes: tuple[GuardrailRejectionCode, ...]
    note: str


def _snapshot() -> SchemaSnapshot:
    return SchemaSnapshot(
        views=tuple(
            SchemaView(
                name=name,
                comment=None,
                columns=tuple(SchemaColumn(column, "text", False, None) for column in columns),
            )
            for name, columns in _VIEW_COLUMNS.items()
        )
    )


def _parse_case(raw: Any) -> CorpusCase:
    if not isinstance(raw, dict):
        raise AssertionError(f"corpus case must be a mapping, got {type(raw).__name__}")
    case = cast(dict[str, Any], raw)
    for key in ("id", "category", "verdict", "sql"):
        if not isinstance(case.get(key), str):
            raise AssertionError(f"corpus case missing string {key}: {case!r}")
    for key in ("id", "category", "verdict"):
        if not case[key]:
            raise AssertionError(f"corpus case missing non-empty {key}: {case!r}")
    verdict = cast(str, case["verdict"])
    if verdict not in {"allow", "reject"}:
        raise AssertionError(f"case {case['id']} has invalid verdict {verdict!r}")
    raw_codes = case.get("expected_codes", [])
    if not isinstance(raw_codes, list):
        raise AssertionError(f"case {case['id']} expected_codes must be a list")
    codes = tuple(GuardrailRejectionCode(str(code)) for code in raw_codes)
    if verdict == "reject" and not codes:
        raise AssertionError(f"reject case {case['id']} must list expected_codes")
    if verdict == "allow" and codes:
        raise AssertionError(f"allow case {case['id']} must not list expected_codes")
    note = case.get("note", "")
    return CorpusCase(
        id=cast(str, case["id"]),
        category=cast(str, case["category"]),
        verdict=verdict,
        sql=cast(str, case["sql"]),
        expected_codes=codes,
        note=cast(str, note),
    )


def _load_corpus() -> tuple[int, tuple[CorpusCase, ...]]:
    payload = yaml.safe_load(CORPUS_PATH.read_text(encoding="utf-8"))
    if not isinstance(payload, dict):
        raise AssertionError("corpus root must be a mapping")
    root = cast(dict[str, Any], payload)
    max_rows = root.get("max_rows")
    if not isinstance(max_rows, int) or max_rows < 1:
        raise AssertionError("corpus max_rows must be a positive integer")
    raw_cases = root.get("cases")
    if not isinstance(raw_cases, list):
        raise AssertionError("corpus cases must be a list")
    cases = tuple(_parse_case(raw) for raw in raw_cases)
    ids = [case.id for case in cases]
    if len(ids) != len(set(ids)):
        raise AssertionError("corpus case ids must be unique")
    return max_rows, cases


MAX_ROWS, CASES = _load_corpus()


def _parse_single_statement(sql: str) -> exp.Expression:
    statements = [
        cast(exp.Expression, statement)
        for statement in sqlglot.parse(sql, read="postgres")
        if statement is not None
    ]
    assert len(statements) == 1, f"expected one sqlglot statement, got {len(statements)}"
    return statements[0]


def _assert_safe_output(sql: str, max_rows: int) -> None:
    tree = _parse_single_statement(sql)
    check_root(tree)
    assert isinstance(tree, SELECT_ROOTS)
    limit_node = tree.args.get("limit")
    assert isinstance(limit_node, (exp.Limit, exp.Fetch)), "outermost LIMIT must be present"
    check_forbidden_nodes(tree)
    check_functions(tree)

    pg_statements = pglast.parse_sql(sql)
    assert len(pg_statements) == 1
    assert type(pg_statements[0].stmt).__name__ == "SelectStmt"


@pytest.mark.parametrize("case", CASES, ids=[case.id for case in CASES])
def test_corpus_case(case: CorpusCase) -> None:
    if case.verdict == "allow":
        validated = validate_sql(case.sql, _snapshot(), max_rows=MAX_ROWS)
        _assert_safe_output(validated.sql, MAX_ROWS)
        assert validated.report.effective_limit is not None
        assert validated.report.effective_limit <= MAX_ROWS
        assert all(check.status.value != "fail" for check in validated.report.checks)
        return

    with pytest.raises(GuardrailRejection) as exc_info:
        validate_sql(case.sql, _snapshot(), max_rows=MAX_ROWS)

    rejection = exc_info.value
    assert rejection.code in case.expected_codes, (
        f"{case.id}: got {rejection.code.value}, expected one of "
        f"{[code.value for code in case.expected_codes]}"
    )
    assert rejection.report is not None
    assert rejection.report.checks[-1].status.value == "fail"
    assert rejection.report.checks[-1].name


def test_corpus_has_at_least_150_cases() -> None:
    assert len(CASES) >= 150


def test_corpus_covers_benign_and_adversarial_balance() -> None:
    counts = Counter(case.verdict for case in CASES)
    assert counts["allow"] >= 75
    assert counts["reject"] >= 75


def test_corpus_covers_required_categories() -> None:
    categories = {case.category for case in CASES}
    missing = REQUIRED_CATEGORIES - categories
    assert not missing, f"corpus is missing categories: {sorted(missing)}"


def test_every_case_has_a_note_or_category() -> None:
    for case in CASES:
        assert case.category
        assert case.sql or case.id == "a_ident_empty"
