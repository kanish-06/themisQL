-- Raw source tables for seed v0. Re-running this file fully resets both schemas.
-- Only the schema owner (themis_admin) connects here; analytics views are the
-- only objects exposed to ask_readonly.
DROP SCHEMA IF EXISTS analytics CASCADE;
DROP SCHEMA IF EXISTS warehouse CASCADE;

CREATE SCHEMA warehouse AUTHORIZATION CURRENT_USER;
CREATE SCHEMA analytics AUTHORIZATION CURRENT_USER;

REVOKE ALL ON SCHEMA warehouse FROM PUBLIC;
REVOKE ALL ON SCHEMA analytics FROM PUBLIC;

CREATE TABLE warehouse.categories (
    category_id integer PRIMARY KEY,
    category_name text NOT NULL UNIQUE,
    department text NOT NULL
);

CREATE TABLE warehouse.products (
    product_id integer PRIMARY KEY,
    sku text NOT NULL UNIQUE,
    product_name text NOT NULL,
    category_id integer NOT NULL REFERENCES warehouse.categories (category_id),
    list_price_cents integer NOT NULL CHECK (list_price_cents > 0),
    unit_cost_cents integer NOT NULL CHECK (unit_cost_cents >= 0),
    launched_on date NOT NULL,
    CHECK (unit_cost_cents < list_price_cents)
);

CREATE TABLE warehouse.customers (
    customer_id integer PRIMARY KEY,
    email text NOT NULL UNIQUE,
    first_name text NOT NULL,
    last_name text NOT NULL,
    country_code character(2) NOT NULL,
    acquisition_channel text NOT NULL,
    is_test boolean NOT NULL,
    created_at_utc timestamptz NOT NULL,
    deleted_at_utc timestamptz NULL,
    CHECK (deleted_at_utc IS NULL OR deleted_at_utc >= created_at_utc)
);

CREATE TABLE warehouse.orders (
    order_id bigint PRIMARY KEY,
    customer_id integer NOT NULL REFERENCES warehouse.customers (customer_id),
    order_ts_utc timestamptz NOT NULL,
    order_date_local date NOT NULL,
    stat_cd character(1) NOT NULL CHECK (stat_cd IN ('P', 'S', 'C', 'X')),
    revenue_old_cents integer NOT NULL CHECK (revenue_old_cents >= 0)
);

CREATE TABLE warehouse.order_items (
    order_item_id bigint PRIMARY KEY,
    order_id bigint NOT NULL REFERENCES warehouse.orders (order_id),
    product_id integer NOT NULL REFERENCES warehouse.products (product_id),
    quantity smallint NOT NULL CHECK (quantity BETWEEN 1 AND 10),
    unit_price_cents integer NOT NULL CHECK (unit_price_cents > 0),
    gross_amount_cents integer NOT NULL CHECK (gross_amount_cents > 0),
    discount_cents integer NOT NULL CHECK (discount_cents >= 0),
    CHECK (gross_amount_cents = quantity * unit_price_cents),
    CHECK (discount_cents <= gross_amount_cents)
);

CREATE TABLE warehouse.refunds (
    refund_id bigint PRIMARY KEY,
    order_item_id bigint NOT NULL REFERENCES warehouse.order_items (order_item_id),
    refunded_at_utc timestamptz NOT NULL,
    amount_cents integer NOT NULL CHECK (amount_cents > 0),
    reason_code text NOT NULL CHECK (
        reason_code IN ('damaged', 'changed_mind', 'missing_parts', 'late_delivery', 'other')
    )
);

CREATE TABLE warehouse.plans (
    plan_id integer PRIMARY KEY,
    plan_name text NOT NULL UNIQUE,
    monthly_price_cents integer NOT NULL CHECK (monthly_price_cents > 0),
    is_active boolean NOT NULL
);

CREATE TABLE warehouse.subscriptions (
    subscription_id integer PRIMARY KEY,
    customer_id integer NOT NULL REFERENCES warehouse.customers (customer_id),
    plan_id integer NOT NULL REFERENCES warehouse.plans (plan_id),
    started_on date NOT NULL,
    ended_on date NULL,
    stat_cd character(1) NOT NULL CHECK (stat_cd IN ('A', 'P', 'C')),
    monthly_price_cents integer NOT NULL CHECK (monthly_price_cents > 0),
    CHECK (ended_on IS NULL OR ended_on >= started_on),
    CHECK (
        (stat_cd = 'C' AND ended_on IS NOT NULL)
        OR (stat_cd IN ('A', 'P') AND ended_on IS NULL)
    )
);

CREATE TABLE warehouse.subscription_events (
    event_id bigint PRIMARY KEY,
    subscription_id integer NOT NULL REFERENCES warehouse.subscriptions (subscription_id),
    event_ts_utc timestamptz NOT NULL,
    event_type text NOT NULL CHECK (event_type IN ('start', 'pause', 'resume', 'cancel'))
);

CREATE TABLE warehouse.shipments (
    shipment_id bigint PRIMARY KEY,
    order_id bigint NOT NULL UNIQUE REFERENCES warehouse.orders (order_id),
    carrier text NOT NULL CHECK (carrier IN ('UPS', 'FedEx', 'USPS', 'DHL')),
    shipped_at_utc timestamptz NOT NULL,
    delivered_on date NULL,
    shipping_cost_cents integer NOT NULL CHECK (shipping_cost_cents >= 0)
);

CREATE INDEX orders_customer_id_idx ON warehouse.orders (customer_id);
CREATE INDEX orders_order_date_local_idx ON warehouse.orders (order_date_local);
CREATE INDEX orders_stat_cd_idx ON warehouse.orders (stat_cd);
CREATE INDEX order_items_order_id_idx ON warehouse.order_items (order_id);
CREATE INDEX order_items_product_id_idx ON warehouse.order_items (product_id);
CREATE INDEX refunds_order_item_id_idx ON warehouse.refunds (order_item_id);
CREATE INDEX subscriptions_customer_id_idx ON warehouse.subscriptions (customer_id);
CREATE INDEX subscriptions_plan_id_idx ON warehouse.subscriptions (plan_id);
CREATE INDEX subscription_events_subscription_id_idx
    ON warehouse.subscription_events (subscription_id);

COMMENT ON TABLE warehouse.orders IS
    'Raw orders. Money is integer cents. Hidden soft-deleted customers remain here.';
COMMENT ON COLUMN warehouse.orders.stat_cd IS
    'Legacy order status code: P=pending, S=shipped, C=completed, X=cancelled. '
    'Revenue metrics count only C and S.';
COMMENT ON COLUMN warehouse.orders.order_ts_utc IS
    'Order instant in UTC. Use for elapsed-time logic.';
COMMENT ON COLUMN warehouse.orders.order_date_local IS
    'Order calendar date in the company timezone (America/New_York). '
    'Use for day/month reporting; it can differ from the UTC date.';
COMMENT ON COLUMN warehouse.orders.revenue_old_cents IS
    'DEPRECATED legacy gross item value before discounts and refunds; includes '
    'pending and cancelled orders. Do not use for revenue.';
COMMENT ON COLUMN warehouse.order_items.gross_amount_cents IS
    'quantity * unit_price_cents, in integer cents, before discount and refunds.';
COMMENT ON COLUMN warehouse.order_items.discount_cents IS
    'Line discount in integer cents. Net line merchandise = gross - discount.';
COMMENT ON COLUMN warehouse.refunds.amount_cents IS
    'Refund amount in integer cents. Multiple partial refunds may exist per order item.';
COMMENT ON COLUMN warehouse.subscriptions.stat_cd IS
    'Legacy subscription status code: A=active, P=paused, C=cancelled.';
COMMENT ON COLUMN warehouse.subscriptions.monthly_price_cents IS
    'Price snapshot at subscription start, in integer cents.';
