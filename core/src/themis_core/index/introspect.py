"""Extended introspection for offline schema indexing (M4).

Introspects analytics views, foreign-key/join metadata, pg_stats / row counts,
and capped low-cardinality sample values. Does not modify target_db.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

import psycopg

from themis_core.schema import (
    SchemaColumn,
    SchemaSnapshot,
    introspect_analytics,
)

DEFAULT_CONNECT_TIMEOUT_SECONDS = 5

ConnectFactory = Callable[..., Any]

# Maximum sample values per low-cardinality column
MAX_SAMPLE_VALUES = 20
# Maximum length of any single sample value before truncation
MAX_SAMPLE_VALUE_LEN = 100
# Maximum distinct values to consider a column "low cardinality"
LOW_CARDINALITY_THRESHOLD = 50
# Maximum rows to scan for DISTINCT sampling
SAMPLE_SCAN_LIMIT = 5000


class IndexIntrospectionError(RuntimeError):
    """Raised when schema index introspection fails."""


@dataclass(frozen=True, slots=True)
class TableStats:
    """Row count and pg_stats summary for a view's underlying relation."""

    view_name: str
    row_count: int | None
    # pg_stats is per underlying base table, not the view directly.
    # We store the most relevant base table's stats if available.


@dataclass(frozen=True, slots=True)
class ColumnSample:
    """Low-cardinality sample values for a column."""

    column_name: str
    values: tuple[str, ...]
    distinct_count: int
    is_low_cardinality: bool


@dataclass(frozen=True, slots=True)
class JoinEdge:
    """Inferred join edge between analytics views."""

    from_table: str
    from_column: str
    to_table: str
    to_column: str
    join_type: str = "inner"
    confidence: float = 1.0
    source: str = "naming"


# ──────────────────────────────────────────────────────────────────────
# Main introspection entry point
# ──────────────────────────────────────────────────────────────────────


def introspect_for_indexing(
    dsn: str,
    *,
    connect_timeout: int = DEFAULT_CONNECT_TIMEOUT_SECONDS,
    connect: ConnectFactory | None = None,
) -> tuple[SchemaSnapshot, tuple[TableStats, ...], tuple[ColumnSample, ...], tuple[JoinEdge, ...]]:
    """Extended introspection for schema indexing.

    Returns:
        - SchemaSnapshot (views/columns from existing introspection)
        - TableStats per view (row counts)
        - ColumnSample per column (low-cardinality values)
        - JoinEdge tuples (inferred FK graph)
    """
    if connect_timeout < 1:
        raise ValueError("connect_timeout must be at least 1")
    connector = connect if connect is not None else psycopg.connect

    # 1. Base schema snapshot (views + columns) - use existing introspection
    # This creates its own connection and is known to work
    snapshot = introspect_analytics(dsn, connect_timeout=connect_timeout, connect=connect)

    # For the remaining queries, use a fresh connection for each query
    # to avoid cursor state issues
    connector = connect if connect is not None else psycopg.connect

    # 2. Row counts per view
    table_stats: tuple[TableStats, ...]
    with (
        connector(dsn, connect_timeout=connect_timeout, autocommit=True) as conn,
        conn.cursor() as cursor,
    ):
        table_stats = _fetch_table_stats(cursor, snapshot)

    # 3. Low-cardinality sample values per column
    column_samples: tuple[ColumnSample, ...]
    with (
        connector(dsn, connect_timeout=connect_timeout, autocommit=True) as conn,
        conn.cursor() as cursor,
    ):
        column_samples = _fetch_column_samples(cursor, snapshot)

    # 4. Inferred join edges between views
    join_edges: tuple[JoinEdge, ...]
    with (
        connector(dsn, connect_timeout=connect_timeout, autocommit=True) as conn,
        conn.cursor() as cursor,
    ):
        join_edges = _infer_join_edges(cursor, snapshot)

    return snapshot, table_stats, column_samples, join_edges


# ──────────────────────────────────────────────────────────────────────
# Table stats (row counts)
# ──────────────────────────────────────────────────────────────────────

_TABLE_STATS_SQL = """
SELECT
    c.relname AS view_name,
    c.reltuples::bigint AS approx_row_count
FROM pg_catalog.pg_class AS c
JOIN pg_catalog.pg_namespace AS n ON n.oid = c.relnamespace
WHERE n.nspname = 'analytics'
  AND c.relkind = 'v'
ORDER BY c.relname;
"""


def _fetch_table_stats(cursor: Any, snapshot: SchemaSnapshot) -> tuple[TableStats, ...]:
    cursor.execute(_TABLE_STATS_SQL)
    rows = cursor.fetchall()
    stats_map = {row[0]: int(row[1]) if row[1] is not None else None for row in rows}
    return tuple(
        TableStats(view_name=view.name, row_count=stats_map.get(view.name))
        for view in snapshot.views
    )


# ──────────────────────────────────────────────────────────────────────
# Low-cardinality column sampling
# ──────────────────────────────────────────────────────────────────────

# Columns that are PII and must never be sampled
PII_COLUMN_NAMES = frozenset(
    {"email", "first_name", "last_name", "phone", "address", "ssn", "credit_card"}
)

# Columns that are high-cardinality identifiers and not useful for sampling
HIGH_CARDINALITY_PATTERNS = ("_id", "_uuid", "_hash", "_token", "_key")


def _is_pii_column(column: SchemaColumn) -> bool:
    name_lower = column.name.lower()
    return name_lower in PII_COLUMN_NAMES


def _is_high_cardinality_id(column: SchemaColumn) -> bool:
    name_lower = column.name.lower()
    return any(
        name_lower.endswith(p) or name_lower == p.rstrip("_") for p in HIGH_CARDINALITY_PATTERNS
    )


def _is_candidate_for_sampling(column: SchemaColumn) -> bool:
    """Heuristic: low-cardinality enum-like columns (text, varchar, char, boolean, smallint)."""
    if _is_pii_column(column):
        return False
    if _is_high_cardinality_id(column):
        return False
    dtype = column.data_type.lower()
    # Sample enums, booleans, small integers, short text
    return any(
        dtype.startswith(t) for t in ("character", "varchar", "text", "boolean", "smallint", "int2")
    )


def _fetch_column_samples(
    cursor: Any,
    snapshot: SchemaSnapshot,
) -> tuple[ColumnSample, ...]:
    """Fetch capped DISTINCT samples for low-cardinality view columns.

    Since pg_stats is on base tables not views, we do capped DISTINCT reads
    directly on the analytics views for candidate columns.
    """
    samples: list[ColumnSample] = []

    for view in snapshot.views:
        for column in view.columns:
            if not _is_candidate_for_sampling(column):
                samples.append(
                    ColumnSample(
                        column_name=f"{view.name}.{column.name}",
                        values=(),
                        distinct_count=0,
                        is_low_cardinality=False,
                    )
                )
                continue

            # Capped DISTINCT query on the view
            # Using psycopg.sql.Identifier for safe identifier quoting (no SQL injection)
            sample_sql = f"""
                SELECT DISTINCT {psycopg.sql.Identifier(column.name).as_string(cursor)}
                FROM analytics.{psycopg.sql.Identifier(view.name).as_string(cursor)}
                WHERE {psycopg.sql.Identifier(column.name).as_string(cursor)} IS NOT NULL
                LIMIT {LOW_CARDINALITY_THRESHOLD + 1}
            """  # noqa: S608
            try:
                cursor.execute(sample_sql)
                values = [str(row[0]) for row in cursor.fetchall()]
                distinct_count = len(values)
                is_low_cardinality = distinct_count <= LOW_CARDINALITY_THRESHOLD

                if is_low_cardinality:
                    # Cap at MAX_SAMPLE_VALUES and truncate long values
                    capped = tuple(v[:MAX_SAMPLE_VALUE_LEN] for v in values[:MAX_SAMPLE_VALUES])
                else:
                    capped = ()

                samples.append(
                    ColumnSample(
                        column_name=f"{view.name}.{column.name}",
                        values=capped,
                        distinct_count=distinct_count,
                        is_low_cardinality=is_low_cardinality,
                    )
                )
            except psycopg.Error:
                # On any error (e.g., permission, type), skip sampling for this column
                samples.append(
                    ColumnSample(
                        column_name=f"{view.name}.{column.name}",
                        values=(),
                        distinct_count=0,
                        is_low_cardinality=False,
                    )
                )

    return tuple(samples)


# ──────────────────────────────────────────────────────────────────────
# Join edge inference (FK graph)
# ──────────────────────────────────────────────────────────────────────

# Known primary key columns per analytics view (from seed schema)
VIEW_PRIMARY_KEYS: dict[str, str] = {
    "categories": "category_id",
    "products": "product_id",
    "customers": "customer_id",
    "orders": "order_id",
    "order_items": "order_item_id",
    "refunds": "refund_id",
    "plans": "plan_id",
    "subscriptions": "subscription_id",
    "subscription_events": "event_id",
    "shipments": "shipment_id",
}


def _infer_join_edges(
    cursor: Any,
    snapshot: SchemaSnapshot,
) -> tuple[JoinEdge, ...]:
    """Infer join edges between analytics views.

    Strategy:
    1. Use naming conventions: columns ending in *_id that match another view's PK
    2. Cross-check against base table FKs in warehouse for confidence boost
    """
    view_columns: dict[str, set[str]] = {
        view.name: {col.name for col in view.columns} for view in snapshot.views
    }

    edges: list[JoinEdge] = []

    # 1. Naming convention: for each view, find *_id columns that match another view's PK
    for from_view, columns in view_columns.items():
        for col in columns:
            if not col.endswith("_id"):
                continue
            # Candidate target view: strip _id and see if it's a view name
            # e.g., category_id -> categories, product_id -> products
            candidate = col[:-3]  # remove "_id"
            # Handle pluralization: category_id -> categories, but order_id -> orders
            # Check exact match first, then plural
            target_view = None
            if candidate in view_columns:
                target_view = candidate
            elif candidate + "s" in view_columns:
                target_view = candidate + "s"
            elif candidate == "customer" and "customers" in view_columns:
                target_view = "customers"
            elif candidate == "order" and "orders" in view_columns:
                target_view = "orders"
            elif candidate == "product" and "products" in view_columns:
                target_view = "products"
            elif candidate == "subscription" and "subscriptions" in view_columns:
                target_view = "subscriptions"
            elif candidate == "category" and "categories" in view_columns:
                target_view = "categories"

            if target_view and target_view != from_view:
                target_pk = VIEW_PRIMARY_KEYS.get(target_view)
                if target_pk:
                    edges.append(
                        JoinEdge(
                            from_table=from_view,
                            from_column=col,
                            to_table=target_view,
                            to_column=target_pk,
                            join_type="inner",
                            confidence=0.9,
                            source="naming",
                        )
                    )

    # 2. Cross-check with base table FKs for confidence boost
    # Query warehouse FKs that map to our views
    base_fk_sql = """
    SELECT
        tc.table_name AS from_table,
        kcu.column_name AS from_column,
        ccu.table_name AS to_table,
        ccu.column_name AS to_column
    FROM information_schema.table_constraints AS tc
    JOIN information_schema.key_column_usage AS kcu
        ON tc.constraint_name = kcu.constraint_name
        AND tc.table_schema = kcu.table_schema
    JOIN information_schema.constraint_column_usage AS ccu
        ON ccu.constraint_name = tc.constraint_name
        AND ccu.table_schema = tc.table_schema
    WHERE tc.constraint_type = 'FOREIGN KEY'
      AND tc.table_schema = 'warehouse'
    """
    cursor.execute(base_fk_sql)
    base_fks = cursor.fetchall()

    # Map warehouse tables to analytics views
    warehouse_to_analytics = {
        "categories": "categories",
        "products": "products",
        "customers": "customers",
        "orders": "orders",
        "order_items": "order_items",
        "refunds": "refunds",
        "plans": "plans",
        "subscriptions": "subscriptions",
        "subscription_events": "subscription_events",
        "shipments": "shipments",
    }

    for from_table, from_col, to_table, to_col in base_fks:
        from_view_fk: str | None = warehouse_to_analytics.get(from_table)
        to_view_fk: str | None = warehouse_to_analytics.get(to_table)
        if (
            from_view_fk
            and to_view_fk
            and from_view_fk in view_columns
            and to_view_fk in view_columns
        ):
            # Find or create edge, boost confidence
            for i, edge in enumerate(edges):
                if (
                    edge.from_table == from_view_fk
                    and edge.from_column == from_col
                    and edge.to_table == to_view_fk
                    and edge.to_column == to_col
                ):
                    # Boost confidence and mark source
                    edges[i] = JoinEdge(
                        from_table=edge.from_table,
                        from_column=edge.from_column,
                        to_table=edge.to_table,
                        to_column=edge.to_column,
                        join_type=edge.join_type,
                        confidence=min(1.0, edge.confidence + 0.1),
                        source="base_fk",
                    )
                    break
            else:
                # New edge from base FK
                edges.append(
                    JoinEdge(
                        from_table=from_view_fk,
                        from_column=from_col,
                        to_table=to_view_fk,
                        to_column=to_col,
                        join_type="inner",
                        confidence=1.0,
                        source="base_fk",
                    )
                )

    # Deduplicate by (from_table, from_column, to_table, to_column)
    seen = set()
    unique_edges = []
    for edge in edges:
        key = (edge.from_table, edge.from_column, edge.to_table, edge.to_column)
        if key not in seen:
            seen.add(key)
            unique_edges.append(edge)

    return tuple(unique_edges)


# ──────────────────────────────────────────────────────────────────────
# Schema fingerprint (re-export from schema.py for convenience)
# ──────────────────────────────────────────────────────────────────────


def compute_schema_fingerprint(snapshot: SchemaSnapshot) -> str:
    """Compute deterministic SHA-256 fingerprint of the analytics schema."""
    from themis_core.schema import schema_fingerprint

    return schema_fingerprint(snapshot)
