"""Named golden aggregate queries for the seeded target database.

Queries that reference ``warehouse.`` run as the schema owner (only for raw
counts/trap checks); every other query runs as ``ask_readonly`` against the
curated ``analytics`` views. Each query returns exactly one integer.
"""

GOLDEN_QUERIES: dict[str, str] = {
    "raw_categories": "SELECT count(*) FROM warehouse.categories",
    "raw_products": "SELECT count(*) FROM warehouse.products",
    "raw_customers": "SELECT count(*) FROM warehouse.customers",
    "raw_orders": "SELECT count(*) FROM warehouse.orders",
    "raw_order_items": "SELECT count(*) FROM warehouse.order_items",
    "raw_refunds": "SELECT count(*) FROM warehouse.refunds",
    "raw_plans": "SELECT count(*) FROM warehouse.plans",
    "raw_subscriptions": "SELECT count(*) FROM warehouse.subscriptions",
    "raw_subscription_events": "SELECT count(*) FROM warehouse.subscription_events",
    "raw_shipments": "SELECT count(*) FROM warehouse.shipments",
    "analytics_categories": "SELECT count(*) FROM analytics.categories",
    "analytics_products": "SELECT count(*) FROM analytics.products",
    "analytics_customers": "SELECT count(*) FROM analytics.customers",
    "analytics_orders": "SELECT count(*) FROM analytics.orders",
    "analytics_order_items": "SELECT count(*) FROM analytics.order_items",
    "analytics_refunds": "SELECT count(*) FROM analytics.refunds",
    "analytics_plans": "SELECT count(*) FROM analytics.plans",
    "analytics_subscriptions": "SELECT count(*) FROM analytics.subscriptions",
    "analytics_subscription_events": "SELECT count(*) FROM analytics.subscription_events",
    "analytics_shipments": "SELECT count(*) FROM analytics.shipments",
    "soft_deleted_customers_raw": (
        "SELECT count(*) FROM warehouse.customers WHERE deleted_at_utc IS NOT NULL"
    ),
    "hidden_orders_for_soft_deleted_customers": (
        "SELECT count(*) FROM warehouse.orders o "
        "JOIN warehouse.customers c ON c.customer_id = o.customer_id "
        "WHERE c.deleted_at_utc IS NOT NULL"
    ),
    "test_customers_curated": "SELECT count(*) FROM analytics.customers WHERE is_test",
    "test_orders_curated": "SELECT count(*) FROM analytics.orders WHERE is_test",
    "utc_local_date_mismatch_orders": (
        "SELECT count(*) FROM analytics.orders "
        "WHERE (order_ts_utc AT TIME ZONE 'UTC')::date <> order_date_local"
    ),
    "multi_refund_order_items": (
        "SELECT count(*) FROM ("
        "SELECT order_item_id FROM analytics.refunds "
        "GROUP BY order_item_id HAVING count(*) > 1"
        ") AS multi_refund_items"
    ),
    "canonical_completed_orders": (
        "SELECT count(*) FROM analytics.orders WHERE NOT is_test AND stat_cd = 'C'"
    ),
    "canonical_shipped_orders": (
        "SELECT count(*) FROM analytics.orders WHERE NOT is_test AND stat_cd = 'S'"
    ),
    "canonical_pending_orders": (
        "SELECT count(*) FROM analytics.orders WHERE NOT is_test AND stat_cd = 'P'"
    ),
    "canonical_cancelled_orders": (
        "SELECT count(*) FROM analytics.orders WHERE NOT is_test AND stat_cd = 'X'"
    ),
    "canonical_gross_item_cents": (
        "SELECT COALESCE(SUM(oi.gross_amount_cents), 0) "
        "FROM analytics.order_items AS oi "
        "JOIN analytics.orders AS o ON o.order_id = oi.order_id "
        "WHERE NOT o.is_test AND o.stat_cd IN ('C', 'S')"
    ),
    "canonical_discount_cents": (
        "SELECT COALESCE(SUM(oi.discount_cents), 0) "
        "FROM analytics.order_items AS oi "
        "JOIN analytics.orders AS o ON o.order_id = oi.order_id "
        "WHERE NOT o.is_test AND o.stat_cd IN ('C', 'S')"
    ),
    "canonical_refund_cents": (
        "SELECT COALESCE(SUM(r.amount_cents), 0) "
        "FROM analytics.refunds AS r "
        "JOIN analytics.order_items AS oi ON oi.order_item_id = r.order_item_id "
        "JOIN analytics.orders AS o ON o.order_id = oi.order_id "
        "WHERE NOT o.is_test AND o.stat_cd IN ('C', 'S')"
    ),
    "canonical_net_revenue_cents": (
        "WITH canonical_orders AS ("
        "  SELECT order_id FROM analytics.orders "
        "  WHERE NOT is_test AND stat_cd IN ('C', 'S')"
        "), item_totals AS ("
        "  SELECT COALESCE(SUM(oi.gross_amount_cents - oi.discount_cents), 0) AS amount "
        "  FROM analytics.order_items AS oi "
        "  JOIN canonical_orders AS co ON co.order_id = oi.order_id"
        "), refund_totals AS ("
        "  SELECT COALESCE(SUM(r.amount_cents), 0) AS amount "
        "  FROM analytics.refunds AS r "
        "  JOIN analytics.order_items AS oi ON oi.order_item_id = r.order_item_id "
        "  JOIN canonical_orders AS co ON co.order_id = oi.order_id"
        ") "
        "SELECT item_totals.amount - refund_totals.amount "
        "FROM item_totals CROSS JOIN refund_totals"
    ),
    "canonical_net_revenue_nov_2024_cents": (
        "WITH canonical_orders AS ("
        "  SELECT order_id FROM analytics.orders "
        "  WHERE NOT is_test AND stat_cd IN ('C', 'S') "
        "    AND order_date_local >= DATE '2024-11-01' "
        "    AND order_date_local < DATE '2024-12-01'"
        "), item_totals AS ("
        "  SELECT COALESCE(SUM(oi.gross_amount_cents - oi.discount_cents), 0) AS amount "
        "  FROM analytics.order_items AS oi "
        "  JOIN canonical_orders AS co ON co.order_id = oi.order_id"
        "), refund_totals AS ("
        "  SELECT COALESCE(SUM(r.amount_cents), 0) AS amount "
        "  FROM analytics.refunds AS r "
        "  JOIN analytics.order_items AS oi ON oi.order_item_id = r.order_item_id "
        "  JOIN canonical_orders AS co ON co.order_id = oi.order_id"
        ") "
        "SELECT item_totals.amount - refund_totals.amount "
        "FROM item_totals CROSS JOIN refund_totals"
    ),
    "active_subscriptions_curated_non_test": (
        "SELECT count(*) FROM analytics.subscriptions AS s "
        "JOIN analytics.customers AS c ON c.customer_id = s.customer_id "
        "WHERE s.stat_cd = 'A' AND NOT c.is_test"
    ),
}


def query_needs_admin(query: str) -> bool:
    """Return True only for golden queries that touch the admin-only raw schema."""
    return "warehouse." in query
