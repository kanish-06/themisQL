"""Schema index data models for M4 retrieval and drift detection."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

# Shared embedding dimension constant.
# Must match 002_schema_index.sql, DeterministicHashEmbedder, and retrieve.py.
EMBEDDING_DIM = 256


@dataclass(frozen=True, slots=True)
class IndexedTable:
    """One indexed analytics view with its retrieval document and embedding."""

    table_name: str
    table_comment: str | None
    row_count: int | None
    ddl: str
    retrieval_doc: str
    embedding: list[float]  # length EMBEDDING_DIM


@dataclass(frozen=True, slots=True)
class IndexedColumn:
    """One indexed column with its retrieval document and embedding."""

    table_name: str
    column_name: str
    data_type: str
    not_null: bool
    column_comment: str | None
    is_pii: bool
    is_low_cardinality: bool
    sample_values: tuple[str, ...]
    retrieval_doc: str
    embedding: list[float]  # length EMBEDDING_DIM


@dataclass(frozen=True, slots=True)
class JoinEdge:
    """Inferred join edge between two analytics views."""

    from_table: str
    from_column: str
    to_table: str
    to_column: str
    join_type: str = "inner"
    confidence: float = 1.0
    source: str = "naming"


@dataclass(frozen=True, slots=True)
class SchemaIndexSnapshot:
    """Complete indexed schema snapshot for one target_db state."""

    schema_fingerprint: str
    tables: tuple[IndexedTable, ...]
    columns: tuple[IndexedColumn, ...]
    join_edges: tuple[JoinEdge, ...]
    metadata: dict[str, Any]


@dataclass(frozen=True, slots=True)
class RetrievalResult:
    """Result of hybrid retrieval over tables and columns."""

    tables: list[IndexedTable]
    columns: list[IndexedColumn]
    scores: dict[str, float]  # key: "table:name" or "column:table.name", value: score
