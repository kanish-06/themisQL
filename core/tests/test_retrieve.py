"""Tests for hybrid retrieval (M4)."""

from __future__ import annotations

from collections.abc import Generator
from typing import Any
from unittest.mock import MagicMock, patch

import pytest
from themis_core.index.retrieve import RetrievalConfig, SchemaRetriever
from themis_core.index.schema import RetrievalResult


@pytest.fixture
def mock_app_db() -> Generator[MagicMock, None, None]:
    """Mock app database with snapshot data for retrieval tests."""
    mock_conn = MagicMock()
    mock_cursor = MagicMock()
    mock_conn.__enter__ = MagicMock(return_value=mock_conn)
    mock_conn.__exit__ = MagicMock(return_value=False)
    mock_conn.cursor.return_value.__enter__.return_value = mock_cursor

    # Mock latest snapshot ID
    mock_cursor.fetchone.return_value = (1,)

    # Mock table data
    table_rows = [
        {
            "table_name": "orders",
            "table_comment": "Curated orders",
            "row_count": 45964,
            "ddl": "CREATE VIEW analytics.orders (...);",
            "retrieval_doc": "Table: orders\nColumns: ...",
            "embedding": [0.1] * 256,
        },
        {
            "table_name": "customers",
            "table_comment": "Curated customers",
            "row_count": 18000,
            "ddl": "CREATE VIEW analytics.customers (...);",
            "retrieval_doc": "Table: customers\nColumns: ...",
            "embedding": [0.2] * 256,
        },
    ]

    # Mock column data
    column_rows = [
        {
            "table_name": "orders",
            "column_name": "order_id",
            "data_type": "bigint",
            "not_null": True,
            "column_comment": None,
            "is_pii": False,
            "is_low_cardinality": False,
            "sample_values": [],
            "retrieval_doc": "Column: orders.order_id",
            "embedding": [0.1] * 256,
        },
        {
            "table_name": "orders",
            "column_name": "stat_cd",
            "data_type": "character(1)",
            "not_null": True,
            "column_comment": "P=pending",
            "is_pii": False,
            "is_low_cardinality": True,
            "sample_values": ["C", "S", "P"],
            "retrieval_doc": "Column: orders.stat_cd",
            "embedding": [0.1] * 256,
        },
        {
            "table_name": "customers",
            "column_name": "customer_id",
            "data_type": "integer",
            "not_null": True,
            "column_comment": None,
            "is_pii": False,
            "is_low_cardinality": False,
            "sample_values": [],
            "retrieval_doc": "Column: customers.customer_id",
            "embedding": [0.2] * 256,
        },
    ]

    call_count = [0]

    def fetchone_side_effect() -> tuple[int, ...] | None:
        call_count[0] += 1
        if call_count[0] == 1:
            return (1,)  # snapshot ID
        return None

    def fetchall_side_effect() -> list[dict[str, Any]]:
        # First call: tables, second call: columns
        if len(mock_cursor.fetchall.call_args_list) == 0:
            return table_rows
        return column_rows

    mock_cursor.fetchone.side_effect = fetchone_side_effect
    mock_cursor.fetchall.side_effect = fetchall_side_effect

    # Mock register_vector to avoid pgvector type info lookup
    with (
        patch("themis_core.index.retrieve.register_vector", return_value=None),
        patch("themis_core.index.retrieve.psycopg.connect", return_value=mock_conn),
    ):
        yield mock_conn


@pytest.fixture
def mock_empty_app_db() -> Generator[MagicMock, None, None]:
    """Mock empty app database for retrieval tests."""
    mock_conn = MagicMock()
    mock_cursor = MagicMock()
    mock_conn.__enter__ = MagicMock(return_value=mock_conn)
    mock_conn.__exit__ = MagicMock(return_value=False)
    mock_conn.cursor.return_value.__enter__.return_value = mock_cursor
    mock_cursor.fetchone.return_value = None  # No snapshots
    with (
        patch("themis_core.index.retrieve.register_vector", return_value=None),
        patch("themis_core.index.retrieve.psycopg.connect", return_value=mock_conn),
    ):
        yield mock_conn


class TestRetrievalConfig:
    """Tests for RetrievalConfig defaults."""

    def test_defaults(self) -> None:
        cfg = RetrievalConfig()
        assert cfg.bm25_weight == 0.5
        assert cfg.vector_weight == 0.5
        assert cfg.candidate_k == 50
        assert cfg.final_table_k == 12
        assert cfg.final_column_k == 24
        assert cfg.token_budget == 8000


class TestSchemaRetriever:
    """Tests for SchemaRetriever."""

    def test_initialization_with_deterministic_embedder(self, mock_app_db: MagicMock) -> None:
        """Should initialize with deterministic embedder by default."""
        retriever = SchemaRetriever("postgresql://test")
        assert retriever is not None

    def test_retrieve_returns_retrieval_result(self, mock_app_db: MagicMock) -> None:
        """Retrieve should return a RetrievalResult."""
        retriever = SchemaRetriever("postgresql://test")
        # The mock_app_db fixture sets up the database with test data
        result = retriever.retrieve("How many orders?")
        assert isinstance(result, RetrievalResult)
        assert hasattr(result, "tables")
        assert hasattr(result, "columns")
        assert hasattr(result, "scores")

    def test_retrieve_empty_on_no_snapshots(self, mock_empty_app_db: MagicMock) -> None:
        """Should return empty result when no snapshots exist."""
        retriever = SchemaRetriever("postgresql://test")
        result = retriever.retrieve("test question")
        assert result.tables == []
        assert result.columns == []
        assert result.scores == {}

    def test_cosine_similarity(self) -> None:
        """Cosine similarity should work correctly."""
        retriever = SchemaRetriever("postgresql://test")
        # Identical vectors
        v1 = [1.0, 0.0, 0.0]
        v2 = [1.0, 0.0, 0.0]
        assert retriever._cosine_similarity(v1, v2) == 1.0

        # Orthogonal vectors
        v3 = [0.0, 1.0, 0.0]
        assert retriever._cosine_similarity(v1, v3) == 0.0

        # Opposite vectors
        v4 = [-1.0, 0.0, 0.0]
        assert retriever._cosine_similarity(v1, v4) == -1.0
        # But we clamp to [0, 1] in retrieval
        assert max(0.0, retriever._cosine_similarity(v1, v4)) == 0.0


class TestTokenize:
    """Tests for query tokenization."""

    def test_tokenize_splits_on_word_boundaries(self) -> None:
        retriever = SchemaRetriever("postgresql://test")
        tokens = retriever._tokenize("How many orders by status?")
        assert "how" in tokens
        assert "many" in tokens
        assert "orders" in tokens
        assert "by" in tokens
        assert "status" in tokens

    def test_tokenize_lowercases(self) -> None:
        retriever = SchemaRetriever("postgresql://test")
        tokens = retriever._tokenize("ORDERS")
        assert tokens == ["orders"]

    def test_tokenize_removes_punctuation(self) -> None:
        retriever = SchemaRetriever("postgresql://test")
        tokens = retriever._tokenize("orders, products; customers!")
        assert tokens == ["orders", "products", "customers"]
