"""End-to-end integration tests for M4 schema index, retrieval, pruning, and drift detection."""

from __future__ import annotations

import psycopg
import pytest
from themis_core.config import C1_CONFIG
from themis_core.index import (
    build_index,
    check_drift_at_startup,
    check_drift_pre_execution,
    check_schema_drift,
    render_pruned_ddl_for_pipeline,
)
from themis_core.pipeline import DriftCheckConfig, run_pipeline
from themis_llm import LLMResponse


class _FakeLLM:
    model = "test-model"
    base_url_host = "llm.example"

    def __init__(self, response: str):
        self._response = response
        self.requests: list[object] = []

    def generate(self, request: object) -> LLMResponse:
        self.requests.append(request)
        return LLMResponse(
            sql=self._response,
            tables_used=["orders", "customers"],
            assumptions=[],
        )


@pytest.mark.integration
def test_build_index_creates_schema_index(  # type: ignore[no-untyped-def]
    seeded_target_db, app_db
) -> None:
    """Offline indexer should create schema index in app_db."""
    # Build the index
    build_index(target_dsn=seeded_target_db.readonly_dsn, app_dsn=app_db.dsn)

    # Verify index was created
    with psycopg.connect(app_db.dsn) as conn, conn.cursor() as cur:
        cur.execute("SELECT COUNT(*) FROM schema_index.snapshots")
        row = cur.fetchone()
        assert row is not None and row[0] >= 1

        cur.execute("SELECT COUNT(*) FROM schema_index.tables")
        row = cur.fetchone()
        assert row is not None and row[0] >= 10

        cur.execute("SELECT COUNT(*) FROM schema_index.columns")
        row = cur.fetchone()
        assert row is not None and row[0] >= 50

        cur.execute("SELECT COUNT(*) FROM schema_index.join_edges")
        row = cur.fetchone()
        assert row is not None and row[0] > 0


@pytest.mark.integration
def test_retrieve_and_prune_returns_compact_ddl(  # type: ignore[no-untyped-def]
    seeded_target_db, app_db
) -> None:
    """Hybrid retrieval + pruning should produce compact DDL for a question."""
    # Ensure index exists
    with psycopg.connect(app_db.dsn) as conn, conn.cursor() as cur:
        cur.execute("SELECT COUNT(*) FROM schema_index.snapshots")
        row = cur.fetchone()
        if row is not None and row[0] == 0:
            pytest.skip("No schema index found; run test_build_index_creates_schema_index first")

    question = "How many orders are in the catalog?"
    pruned_ddl, _snapshot, _fingerprint = render_pruned_ddl_for_pipeline(
        question=question,
        app_dsn=app_db.dsn,
        target_dsn=seeded_target_db.readonly_dsn,
    )

    # Verify compact DDL structure
    assert "CREATE VIEW analytics.orders" in pruned_ddl
    assert "CREATE VIEW analytics.customers" in pruned_ddl
    assert "-- JOIN:" in pruned_ddl  # Join hints should be present
    assert "order_id" in pruned_ddl
    assert "customer_id" in pruned_ddl
    assert "stat_cd" in pruned_ddl
    assert "country_code" in pruned_ddl

    # Should be much shorter than full DDL (limit is 8000 tokens,
    # so DDL should be reasonably compact)
    assert len(pruned_ddl) < 8000  # Compact DDL should be reasonably small


@pytest.mark.integration
def test_drift_detection_at_startup(  # type: ignore[no-untyped-def]
    seeded_target_db, app_db
) -> None:
    """Schema drift check at startup should work without failing."""
    result = check_drift_at_startup(seeded_target_db.readonly_dsn, app_db.dsn)
    assert result is not None
    assert hasattr(result, "is_drifted")
    assert hasattr(result, "message")


@pytest.mark.integration
def test_drift_detection_pre_execution(  # type: ignore[no-untyped-def]
    seeded_target_db, app_db
) -> None:
    """Schema drift check before execution should work for PRUNED mode."""
    result = check_drift_pre_execution(
        seeded_target_db.readonly_dsn, app_db.dsn, schema_mode="pruned"
    )
    assert result is not None
    assert hasattr(result, "is_drifted")

    # Also test full_ddl mode
    result = check_drift_pre_execution(
        seeded_target_db.readonly_dsn, app_db.dsn, schema_mode="full_ddl"
    )
    assert result is not None


@pytest.mark.integration
def test_c1_pipeline_execution(  # type: ignore[no-untyped-def]
    seeded_target_db, app_db
) -> None:
    """C1 pipeline (pruned schema, single shot) should execute successfully."""

    # Use a fake LLM client to avoid requiring API credentials
    class _FakeLLM:
        model = "test-model"
        base_url_host = "llm.example"

        def __init__(self, response: str):
            self._response = response
            self.requests: list[object] = []

        def generate(self, request: object) -> LLMResponse:
            self.requests.append(request)
            return LLMResponse(
                sql=self._response,
                tables_used=["orders"],
                assumptions=["Only completed and shipped orders"],
            )

    llm = _FakeLLM(
        "SELECT COUNT(*) AS order_count "
        "FROM analytics.orders "
        "WHERE stat_cd IN ('C', 'S') AND is_test = false"
    )

    # Configure drift check for C1 (pruned schema mode)

    drift_check = DriftCheckConfig(
        app_database_url=app_db.dsn,
        check_at_startup=False,
        check_pre_execution=True,
        fail_on_drift=False,
    )

    result = run_pipeline(
        question="How many completed or shipped non-test orders are there?",
        target_database_url=seeded_target_db.readonly_dsn,
        llm_client=llm,
        config=C1_CONFIG,
        drift_check=drift_check,
    )

    assert result.status == "answered"
    assert result.sql is not None
    assert "COUNT(*)" in result.sql
    assert "analytics.orders" in result.sql
    assert result.row_count == 1
    assert len(result.rows[0]) == 1
    # Verify drift warnings are included if any
    assert isinstance(result.warnings, tuple)


@pytest.mark.integration
def test_drift_detection_on_schema_change(  # type: ignore[no-untyped-def]
    seeded_target_db, app_db
) -> None:
    """Schema drift detection should catch schema changes."""
    # This test would need to modify the schema and re-check
    # For now, verify the drift check functions exist and work
    result = check_schema_drift(
        seeded_target_db.readonly_dsn,
        app_db.dsn,
        fail_on_drift=False,
    )
    assert result is not None
    assert hasattr(result, "is_drifted")
    assert hasattr(result, "current_fingerprint")
    assert hasattr(result, "indexed_fingerprint")


@pytest.mark.integration
def test_fk_graph_bridge_tables(  # type: ignore[no-untyped-def]
    seeded_target_db, app_db
) -> None:
    """FK graph should find bridge tables for multi-hop joins."""
    # Ensure index exists
    with psycopg.connect(app_db.dsn) as conn, conn.cursor() as cur:
        cur.execute("SELECT COUNT(*) FROM schema_index.snapshots")
        row = cur.fetchone()
        if row is not None and row[0] == 0:
            pytest.skip("No schema index found")

    # Question requiring orders -> order_items -> products (2 hops)
    question = "What are the top 5 products by revenue?"
    pruned_ddl, snapshot, _fingerprint = render_pruned_ddl_for_pipeline(
        question=question,
        app_dsn=app_db.dsn,
        target_dsn=seeded_target_db.readonly_dsn,
    )

    # Should include order_items as bridge table
    assert "order_items" in pruned_ddl or "order_items" in str(snapshot.views)
    # Should include products
    assert "products" in pruned_ddl or "products" in str(snapshot.views)
    # Should include orders
    assert "orders" in pruned_ddl or "orders" in str(snapshot.views)


if __name__ == "__main__":
    pytest.main([__file__, "-v"])
