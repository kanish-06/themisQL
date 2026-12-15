-- Curated, read-only surface exposed to ask_readonly. PII columns are omitted,
-- soft-deleted customers and every row that depends on them are hidden, and
-- test accounts remain visible behind an explicit is_test flag. Views execute
-- with the permissions of their owner (themis_admin), so ask_readonly needs no
-- privileges on warehouse.
CREATE VIEW analytics.categories AS
SELECT
    c.category_id,
    c.category_name,
    c.department
FROM warehouse.categories AS c;

CREATE VIEW analytics.products AS
SELECT
    p.product_id,
    p.sku,
    p.product_name,
    p.category_id,
    p.list_price_cents,
    p.unit_cost_cents,
    p.launched_on
FROM warehouse.products AS p;

CREATE VIEW analytics.customers AS
SELECT
    c.customer_id,
    c.country_code,
    c.acquisition_channel,
    c.is_test,
    c.created_at_utc
FROM warehouse.customers AS c
WHERE c.deleted_at_utc IS NULL;

CREATE VIEW analytics.orders AS
SELECT
    o.order_id,
    o.customer_id,
    o.order_ts_utc,
    o.order_date_local,
    o.stat_cd,
    c.is_test,
    o.revenue_old_cents
FROM warehouse.orders AS o
JOIN warehouse.customers AS c ON c.customer_id = o.customer_id
WHERE c.deleted_at_utc IS NULL;

CREATE VIEW analytics.order_items AS
SELECT
    oi.order_item_id,
    oi.order_id,
    oi.product_id,
    oi.quantity,
    oi.unit_price_cents,
    oi.gross_amount_cents,
    oi.discount_cents
FROM warehouse.order_items AS oi
JOIN warehouse.orders AS o ON o.order_id = oi.order_id
JOIN warehouse.customers AS c ON c.customer_id = o.customer_id
WHERE c.deleted_at_utc IS NULL;

CREATE VIEW analytics.refunds AS
SELECT
    r.refund_id,
    r.order_item_id,
    r.refunded_at_utc,
    r.amount_cents,
    r.reason_code
FROM warehouse.refunds AS r
JOIN warehouse.order_items AS oi ON oi.order_item_id = r.order_item_id
JOIN warehouse.orders AS o ON o.order_id = oi.order_id
JOIN warehouse.customers AS c ON c.customer_id = o.customer_id
WHERE c.deleted_at_utc IS NULL;

CREATE VIEW analytics.plans AS
SELECT
    p.plan_id,
    p.plan_name,
    p.monthly_price_cents,
    p.is_active
FROM warehouse.plans AS p;

CREATE VIEW analytics.subscriptions AS
SELECT
    s.subscription_id,
    s.customer_id,
    s.plan_id,
    s.started_on,
    s.ended_on,
    s.stat_cd,
    s.monthly_price_cents,
    c.is_test
FROM warehouse.subscriptions AS s
JOIN warehouse.customers AS c ON c.customer_id = s.customer_id
WHERE c.deleted_at_utc IS NULL;

CREATE VIEW analytics.subscription_events AS
SELECT
    e.event_id,
    e.subscription_id,
    e.event_ts_utc,
    e.event_type
FROM warehouse.subscription_events AS e
JOIN warehouse.subscriptions AS s ON s.subscription_id = e.subscription_id
JOIN warehouse.customers AS c ON c.customer_id = s.customer_id
WHERE c.deleted_at_utc IS NULL;

CREATE VIEW analytics.shipments AS
SELECT
    sh.shipment_id,
    sh.order_id,
    sh.carrier,
    sh.shipped_at_utc,
    sh.delivered_on,
    sh.shipping_cost_cents
FROM warehouse.shipments AS sh
JOIN warehouse.orders AS o ON o.order_id = sh.order_id
JOIN warehouse.customers AS c ON c.customer_id = o.customer_id
WHERE c.deleted_at_utc IS NULL;

COMMENT ON VIEW analytics.customers IS
    'Curated customers: PII (name, email) omitted; soft-deleted customers hidden. '
    'Test accounts remain visible with is_test = true.';
COMMENT ON VIEW analytics.orders IS
    'Curated orders: orders of soft-deleted customers hidden; soft-deleted customers '
    'hidden. Test accounts remain visible and must be filtered with is_test = false.';
COMMENT ON VIEW analytics.order_items IS
    'Curated order items: rows belonging to hidden soft-deleted customers omitted.';
COMMENT ON VIEW analytics.refunds IS
    'Curated refunds: one row per (possibly partial) refund; multiple rows per item possible.';
COMMENT ON VIEW analytics.subscriptions IS
    'Curated subscriptions: soft-deleted customers hidden; test accounts flagged with is_test.';
COMMENT ON VIEW analytics.subscription_events IS
    'Curated subscription events for visible subscriptions.';
COMMENT ON VIEW analytics.shipments IS
    'Curated shipments for visible orders.';

COMMENT ON COLUMN analytics.customers.is_test IS
    'True for internal/test accounts. Customer-scoped metrics must exclude is_test rows.';
COMMENT ON COLUMN analytics.orders.stat_cd IS
    'Legacy status code: P=pending, S=shipped, C=completed, X=cancelled. '
    'Revenue metrics count only C and S.';
COMMENT ON COLUMN analytics.orders.order_ts_utc IS
    'Order instant in UTC. Use for elapsed-time logic.';
COMMENT ON COLUMN analytics.orders.order_date_local IS
    'Calendar date in America/New_York. Can differ from the UTC date; use for '
    'day/month reporting.';
COMMENT ON COLUMN analytics.orders.revenue_old_cents IS
    'DEPRECATED. Legacy gross item value before discounts/refunds, including '
    'pending and cancelled orders. Do not use for revenue.';
COMMENT ON COLUMN analytics.orders.is_test IS
    'Denormalized from the customer. Exclude is_test rows from revenue and order metrics.';
COMMENT ON COLUMN analytics.order_items.gross_amount_cents IS
    'quantity * unit_price_cents in integer cents, before discount and refunds.';
COMMENT ON COLUMN analytics.order_items.discount_cents IS
    'Line discount in integer cents. Net line merchandise = gross - discount.';
COMMENT ON COLUMN analytics.refunds.amount_cents IS
    'Refund amount in integer cents. Aggregate refunds per order_item before joining '
    'to order_items to avoid fan-out.';
COMMENT ON COLUMN analytics.subscriptions.stat_cd IS
    'Legacy status code: A=active, P=paused, C=cancelled.';
