"""Unit tests for AST conformance checker (M5)."""

from __future__ import annotations

from themis_core.schema import SchemaColumn, SchemaSnapshot, SchemaView
from themis_core.semantic.conformance import (
    check_conformance,
    conformance_to_failure,
)
from themis_core.semantic.loader import load_all
from themis_core.semantic.models import MetricBindings
from themis_core.semantic.resolver import resolve_question


def _get_bindings(question: str) -> MetricBindings:
    glossary, tables, examples = load_all()
    return resolve_question(question, glossary, tables, examples)


def _mock_snapshot() -> SchemaSnapshot:
    """Create a minimal SchemaSnapshot for testing."""
    views = [
        SchemaView(
            name="orders",
            comment=None,
            columns=(
                SchemaColumn(name="order_id", data_type="bigint", not_null=True, comment=None),
                SchemaColumn(name="customer_id", data_type="bigint", not_null=True, comment=None),
                SchemaColumn(name="stat_cd", data_type="char", not_null=True, comment=None),
                SchemaColumn(name="is_test", data_type="boolean", not_null=True, comment=None),
                SchemaColumn(
                    name="ord_ts_utc",
                    data_type="timestamp with time zone",
                    not_null=True,
                    comment=None,
                ),
                SchemaColumn(
                    name="order_date_local", data_type="date", not_null=True, comment=None
                ),
            ),
        ),
        SchemaView(
            name="order_items",
            comment=None,
            columns=(
                SchemaColumn(name="order_item_id", data_type="bigint", not_null=True, comment=None),
                SchemaColumn(name="order_id", data_type="bigint", not_null=True, comment=None),
                SchemaColumn(name="product_id", data_type="bigint", not_null=True, comment=None),
                SchemaColumn(
                    name="gross_amount_cents", data_type="bigint", not_null=True, comment=None
                ),
                SchemaColumn(
                    name="discount_cents", data_type="bigint", not_null=True, comment=None
                ),
                SchemaColumn(name="quantity", data_type="integer", not_null=True, comment=None),
            ),
        ),
        SchemaView(
            name="refunds",
            comment=None,
            columns=(
                SchemaColumn(name="refund_id", data_type="bigint", not_null=True, comment=None),
                SchemaColumn(name="order_item_id", data_type="bigint", not_null=True, comment=None),
                SchemaColumn(name="amount_cents", data_type="bigint", not_null=True, comment=None),
            ),
        ),
        SchemaView(
            name="customers",
            comment=None,
            columns=(
                SchemaColumn(name="customer_id", data_type="bigint", not_null=True, comment=None),
                SchemaColumn(name="is_test", data_type="boolean", not_null=True, comment=None),
                SchemaColumn(name="country_code", data_type="char", not_null=True, comment=None),
                SchemaColumn(name="channel", data_type="char", not_null=True, comment=None),
            ),
        ),
        SchemaView(
            name="products",
            comment=None,
            columns=(
                SchemaColumn(name="product_id", data_type="bigint", not_null=True, comment=None),
                SchemaColumn(name="category_id", data_type="bigint", not_null=True, comment=None),
            ),
        ),
        SchemaView(
            name="categories",
            comment=None,
            columns=(
                SchemaColumn(name="category_id", data_type="bigint", not_null=True, comment=None),
                SchemaColumn(
                    name="category_name", data_type="varchar", not_null=True, comment=None
                ),
                SchemaColumn(name="department", data_type="varchar", not_null=True, comment=None),
            ),
        ),
    ]
    return SchemaSnapshot(views=tuple(views))


class TestConformanceRequiredFilters:
    def test_passes_when_required_filters_present(self) -> None:
        bindings = _get_bindings("What was net revenue?")
        sql = """
        SELECT SUM(oi.gross_amount_cents - oi.discount_cents) / 100.0 AS net_revenue
        FROM analytics.order_items AS oi
        JOIN analytics.orders AS o ON o.order_id = oi.order_id
        WHERE o.stat_cd IN ('C', 'S') AND NOT o.is_test
        """
        report = check_conformance(sql, bindings, _mock_snapshot())
        assert not report.has_failures()

    def test_fails_when_required_filter_missing(self) -> None:
        bindings = _get_bindings("What was net revenue?")
        sql = """
        SELECT SUM(oi.gross_amount_cents - oi.discount_cents) / 100.0 AS net_revenue
        FROM analytics.order_items AS oi
        JOIN analytics.orders AS o ON o.order_id = oi.order_id
        -- Missing stat_cd and is_test filters
        """
        report = check_conformance(sql, bindings, _mock_snapshot())
        assert report.has_failures()
        msgs = report.failure_messages()
        assert any("required" in m for m in msgs)

    def test_passes_with_stat_cd_in_where(self) -> None:
        bindings = _get_bindings("What was net revenue?")
        sql = """
        SELECT SUM(oi.gross_amount_cents - oi.discount_cents) / 100.0 AS net_revenue
        FROM analytics.order_items AS oi
        JOIN analytics.orders AS o ON o.order_id = oi.order_id
        WHERE o.stat_cd IN ('C', 'S') AND o.is_test = false
        """
        report = check_conformance(sql, bindings, _mock_snapshot())
        assert not report.has_failures()


class TestConformanceDefaultExclusions:
    def test_passes_when_is_test_excluded(self) -> None:
        bindings = _get_bindings("What was net revenue?")
        sql = """
        SELECT SUM(oi.gross_amount_cents - oi.discount_cents) / 100.0 AS net_revenue
        FROM analytics.order_items AS oi
        JOIN analytics.orders AS o ON o.order_id = oi.order_id
        WHERE o.stat_cd IN ('C', 'S') AND o.is_test = false
        """
        report = check_conformance(sql, bindings, _mock_snapshot())
        assert not report.has_failures()

    def test_fails_when_is_test_missing(self) -> None:
        bindings = _get_bindings("What was net revenue?")
        sql = """
        SELECT SUM(oi.gross_amount_cents - oi.discount_cents) / 100.0 AS net_revenue
        FROM analytics.order_items AS oi
        JOIN analytics.orders AS o ON o.order_id = oi.order_id
        WHERE o.stat_cd IN ('C', 'S')
        """
        report = check_conformance(sql, bindings, _mock_snapshot())
        assert report.has_failures()
        msgs = report.failure_messages()
        assert any("default" in m for m in msgs)


class TestConformanceMetricTables:
    def test_passes_when_required_tables_referenced(self) -> None:
        bindings = _get_bindings("What was net revenue?")
        sql = """
        SELECT SUM(oi.gross_amount_cents - oi.discount_cents) / 100.0 AS net_revenue
        FROM analytics.order_items AS oi
        JOIN analytics.orders AS o ON o.order_id = oi.order_id
        WHERE o.stat_cd IN ('C', 'S') AND NOT o.is_test
        """
        report = check_conformance(sql, bindings, _mock_snapshot())
        assert not report.has_failures()

    def test_fails_when_invalid_table_referenced(self) -> None:
        bindings = _get_bindings("What was net revenue?")
        sql = """
        SELECT SUM(oi.gross_amount_cents - oi.discount_cents) / 100.0 AS net_revenue
        FROM analytics.nonexistent_table AS oi
        WHERE oi.order_id IS NOT NULL
        """
        report = check_conformance(sql, bindings, _mock_snapshot())
        assert report.has_failures()
        msgs = report.failure_messages()
        assert any("not found in schema" in m or "invalid" in m for m in msgs)


class TestConformanceJoinGrain:
    def test_passes_basic_check(self) -> None:
        bindings = _get_bindings("What was net revenue?")
        sql = """
        SELECT SUM(oi.gross_amount_cents - oi.discount_cents) / 100.0 AS net_revenue
        FROM analytics.order_items AS oi
        JOIN analytics.orders AS o ON o.order_id = oi.order_id
        WHERE o.stat_cd IN ('C', 'S') AND NOT o.is_test
        """
        report = check_conformance(sql, bindings, _mock_snapshot())
        # join_grain check is basic and may pass or skip
        assert report.passed >= 1  # at least required_filters passes


class TestConformanceToFailure:
    def test_returns_failure_when_report_has_failures(self) -> None:
        bindings = _get_bindings("What was net revenue?")
        sql = """
        SELECT SUM(oi.gross_amount_cents - oi.discount_cents) / 100.0 AS net_revenue
        FROM analytics.order_items AS oi
        JOIN analytics.orders AS o ON o.order_id = oi.order_id
        """
        report = check_conformance(sql, bindings, _mock_snapshot())
        failure = conformance_to_failure(report)
        assert failure is not None
        assert failure.failure_class.value == "policy_scope"

    def test_returns_none_when_report_passes(self) -> None:
        bindings = _get_bindings("What was net revenue?")
        sql = """
        SELECT SUM(oi.gross_amount_cents - oi.discount_cents) / 100.0 AS net_revenue
        FROM analytics.order_items AS oi
        JOIN analytics.orders AS o ON o.order_id = oi.order_id
        WHERE o.stat_cd IN ('C', 'S') AND NOT o.is_test
        """
        report = check_conformance(sql, bindings, _mock_snapshot())
        failure = conformance_to_failure(report)
        assert failure is None


class TestConformanceWithCTE:
    def test_passes_with_cte_pattern(self) -> None:
        """Test the canonical net_revenue CTE pattern passes conformance."""
        bindings = _get_bindings("What was net revenue?")
        sql = """
        WITH canonical_orders AS (
            SELECT order_id
            FROM analytics.orders
            WHERE stat_cd IN ('C', 'S') AND NOT is_test
        ),
        item_totals AS (
            SELECT SUM(oi.gross_amount_cents - oi.discount_cents) AS amount_cents
            FROM analytics.order_items AS oi
            JOIN canonical_orders AS co ON co.order_id = oi.order_id
        ),
        refund_totals AS (
            SELECT SUM(r.amount_cents) AS amount_cents
            FROM analytics.refunds AS r
            JOIN analytics.order_items AS oi ON oi.order_item_id = r.order_item_id
            JOIN canonical_orders AS co ON co.order_id = oi.order_id
        )
        SELECT (item_totals.amount_cents - refund_totals.amount_cents) / 100.0 AS net_revenue
        FROM item_totals CROSS JOIN refund_totals
        """
        report = check_conformance(sql, bindings, _mock_snapshot())
        assert not report.has_failures()


class TestConformanceActiveCustomers:
    def test_passes_both_is_test_filters(self) -> None:
        bindings = _get_bindings("How many active customers?")
        sql = """
        SELECT COUNT(DISTINCT o.customer_id)
        FROM analytics.orders AS o
        JOIN analytics.customers AS c ON c.customer_id = o.customer_id
        WHERE o.stat_cd IN ('C', 'S')
          AND NOT o.is_test
          AND NOT c.is_test
        """
        report = check_conformance(sql, bindings, _mock_snapshot())
        assert not report.has_failures()

    def test_fails_missing_customers_is_test(self) -> None:
        bindings = _get_bindings("How many active customers?")
        sql = """
        SELECT COUNT(DISTINCT o.customer_id)
        FROM analytics.orders AS o
        JOIN analytics.customers AS c ON c.customer_id = o.customer_id
        WHERE o.stat_cd IN ('C', 'S')
          AND NOT o.is_test
        """
        report = check_conformance(sql, bindings, _mock_snapshot())
        assert report.has_failures()
