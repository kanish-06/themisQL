"""Integration tests for analytics view/column introspection and DDL rendering."""

from __future__ import annotations

import pytest
from integration_support import SeededTargetDb
from themis_core.schema import (
    introspect_analytics,
    render_full_ddl,
    schema_fingerprint,
)

pytestmark = pytest.mark.integration

EXPECTED_VIEWS = {
    "categories",
    "customers",
    "order_items",
    "orders",
    "plans",
    "products",
    "refunds",
    "shipments",
    "subscription_events",
    "subscriptions",
}


def test_introspection_lists_every_curated_view(seeded_target_db: SeededTargetDb) -> None:
    snapshot = introspect_analytics(seeded_target_db.readonly_dsn)

    assert {view.name for view in snapshot.views} == EXPECTED_VIEWS


def test_introspection_includes_types_and_comments(
    seeded_target_db: SeededTargetDb,
) -> None:
    snapshot = introspect_analytics(seeded_target_db.readonly_dsn)
    orders = next(view for view in snapshot.views if view.name == "orders")
    columns = {column.name: column for column in orders.columns}

    assert columns["stat_cd"].data_type == "character(1)"
    # PostgreSQL does not propagate NOT NULL constraints to view columns.
    assert columns["stat_cd"].not_null is False
    assert [column.name for column in orders.columns][:2] == ["order_id", "customer_id"]
    assert columns["stat_cd"].comment is not None
    assert "Legacy status code" in columns["stat_cd"].comment
    assert orders.comment is not None
    assert "Curated orders" in orders.comment
    assert "warehouse" not in render_full_ddl(snapshot)


def test_snapshot_and_fingerprint_are_stable_across_runs(
    seeded_target_db: SeededTargetDb,
) -> None:
    first = introspect_analytics(seeded_target_db.readonly_dsn)
    second = introspect_analytics(seeded_target_db.readonly_dsn)

    assert first == second
    assert schema_fingerprint(first) == schema_fingerprint(second)
    assert len(schema_fingerprint(first)) == 64
