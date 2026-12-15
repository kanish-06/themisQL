"""Load generated seed rows into the target database and apply views/grants."""

from __future__ import annotations

from collections.abc import Sequence
from importlib.resources import files
from pathlib import Path

import psycopg
from psycopg import sql

from .generator import Row, SeedData


def _package_sql(filename: str) -> str:
    return files("themis_seed").joinpath("sql").joinpath(filename).read_text(encoding="utf-8")


def _copy_tables(
    data: SeedData,
) -> tuple[tuple[str, Sequence[Row], str], ...]:
    """Return (table name, rows, column list) in foreign-key-safe COPY order."""
    return (
        (
            "categories",
            data.categories,
            "category_id, category_name, department",
        ),
        (
            "products",
            data.products,
            "product_id, sku, product_name, category_id, list_price_cents, "
            "unit_cost_cents, launched_on",
        ),
        (
            "customers",
            data.customers,
            "customer_id, email, first_name, last_name, country_code, "
            "acquisition_channel, is_test, created_at_utc, deleted_at_utc",
        ),
        (
            "orders",
            data.orders,
            "order_id, customer_id, order_ts_utc, order_date_local, stat_cd, revenue_old_cents",
        ),
        (
            "order_items",
            data.order_items,
            "order_item_id, order_id, product_id, quantity, unit_price_cents, "
            "gross_amount_cents, discount_cents",
        ),
        (
            "refunds",
            data.refunds,
            "refund_id, order_item_id, refunded_at_utc, amount_cents, reason_code",
        ),
        (
            "plans",
            data.plans,
            "plan_id, plan_name, monthly_price_cents, is_active",
        ),
        (
            "subscriptions",
            data.subscriptions,
            "subscription_id, customer_id, plan_id, started_on, ended_on, stat_cd, "
            "monthly_price_cents",
        ),
        (
            "subscription_events",
            data.subscription_events,
            "event_id, subscription_id, event_ts_utc, event_type",
        ),
        (
            "shipments",
            data.shipments,
            "shipment_id, order_id, carrier, shipped_at_utc, delivered_on, shipping_cost_cents",
        ),
    )


def apply_seed(database_url: str, data: SeedData, grants_sql_path: Path) -> None:
    """Reset warehouse/analytics, COPY all rows, recreate views, grant and ANALYZE."""
    schema_sql = _package_sql("schema.sql")
    views_sql = _package_sql("views.sql")
    grants_sql = grants_sql_path.read_text(encoding="utf-8")

    with psycopg.connect(database_url) as connection:
        connection.execute(schema_sql)
        with connection.cursor() as cursor:
            for table_name, rows, columns in _copy_tables(data):
                statement = sql.SQL("COPY warehouse.{} ({}) FROM STDIN").format(
                    sql.Identifier(table_name),
                    sql.SQL(columns),
                )
                with cursor.copy(statement) as copy:
                    for row in rows:
                        copy.write_row(row)
        connection.execute(views_sql)
        connection.execute(grants_sql)
        connection.execute("ANALYZE")
        connection.commit()
