"""Token-budget pruning and compact DDL rendering (M4).

Caps context at ~8 tables and configurable token budget. Renders compact DDL
with comments, FK hints, and capped enum sample values.
"""

from __future__ import annotations

from dataclasses import dataclass

import tiktoken

from themis_core.index.embed import EmbeddingClient
from themis_core.index.graph import expand_with_bridge_tables, get_join_hints
from themis_core.index.retrieve import RetrievalConfig
from themis_core.index.schema import (
    IndexedColumn,
    IndexedTable,
    JoinEdge,
    RetrievalResult,
    SchemaIndexSnapshot,
)
from themis_core.schema import SchemaSnapshot

# Approximate token costs for rendering
TOKEN_COST_PER_CHAR = 1 / 4  # Rough estimate: 4 chars per token
TOKEN_COST_TABLE_HEADER = 50
TOKEN_COST_COLUMN_LINE = 30
TOKEN_COST_SAMPLE_VALUE = 10
TOKEN_COST_JOIN_HINT = 40

DEFAULT_TOKEN_BUDGET = 8000
MAX_TABLES = 8


@dataclass(frozen=True, slots=True)
class PrunedContext:
    """Pruned schema context ready for prompt injection."""

    ddl: str
    tables: tuple[IndexedTable, ...]
    columns: tuple[IndexedColumn, ...]
    join_hints: tuple[str, ...]
    token_estimate: int
    truncated: bool


@dataclass(frozen=True, slots=True)
class PruneConfig:
    """Configuration for pruning."""

    token_budget: int = DEFAULT_TOKEN_BUDGET
    max_tables: int = MAX_TABLES
    max_columns_per_table: int = 20
    include_samples: bool = True
    include_join_hints: bool = True


DEFAULT_PRUNE_CONFIG = PruneConfig()


def estimate_tokens(text: str) -> int:
    """Estimate token count using tiktoken if available, else char-based fallback."""
    try:
        enc = tiktoken.get_encoding("cl100k_base")
        return len(enc.encode(text))
    except Exception:
        return int(len(text) * TOKEN_COST_PER_CHAR)


def prune_and_render(
    retrieval: RetrievalResult,
    snapshot: SchemaIndexSnapshot,
    *,
    config: PruneConfig = DEFAULT_PRUNE_CONFIG,
) -> PrunedContext:
    """Prune retrieval results to token budget and render compact DDL."""

    # 1. Expand with bridge tables for joins
    table_names = [t.table_name for t in retrieval.tables]
    expanded = expand_with_bridge_tables(
        table_names,
        snapshot,
        max_bridge_tables=config.max_tables - len(table_names),
    )

    # 2. Limit tables to max_tables
    all_table_names = list(expanded.all_tables)[: config.max_tables]
    selected_tables = [t for t in retrieval.tables if t.table_name in all_table_names]
    # Add bridge tables that might not be in retrieval results
    for name in all_table_names:
        if not any(t.table_name == name for t in selected_tables):
            # Find in snapshot
            for snap_table in snapshot.tables:
                if snap_table.table_name == name:
                    selected_tables.append(snap_table)
                    break

    # 3. Select columns for these tables (prioritize retrieved columns)
    selected_table_names = {t.table_name for t in selected_tables}
    table_columns: dict[str, list[IndexedColumn]] = {}
    for col in retrieval.columns:
        if col.table_name in selected_table_names:
            table_columns.setdefault(col.table_name, []).append(col)

    # Add non-retrieved columns from selected tables up to limit
    for table in selected_tables:
        existing = {c.column_name for c in table_columns.get(table.table_name, [])}
        for snap_col in snapshot.columns:
            if (
                snap_col.table_name == table.table_name
                and snap_col.column_name not in existing
                and len(table_columns.get(table.table_name, [])) < config.max_columns_per_table
            ):
                table_columns.setdefault(table.table_name, []).append(snap_col)

    # 4. Render compact DDL with token budget awareness
    ddl_parts = [
        "-- themisQL pruned DDL (M4 schema_mode=pruned).",
        "-- Only tables and columns relevant to the question are shown.",
        "-- Join hints below indicate how to connect tables.",
        "",
    ]

    join_hints = tuple(get_join_hints(expanded)) if config.include_join_hints else ()
    current_tokens = estimate_tokens("\n".join(ddl_parts))

    # Render each table
    rendered_tables: list[IndexedTable] = []
    rendered_columns: list[IndexedColumn] = []
    truncated = False

    for table in selected_tables:
        if current_tokens >= config.token_budget:
            truncated = True
            break

        cols = table_columns.get(table.table_name, [])
        if not cols:
            continue

        # Build table DDL
        table_ddl = _render_compact_table_ddl(
            table,
            cols,
            include_samples=config.include_samples,
        )
        table_tokens = estimate_tokens(table_ddl)

        if current_tokens + table_tokens > config.token_budget:
            # Try to fit by reducing columns
            if len(cols) > 5:
                # Keep only first N columns that fit
                for n in range(len(cols), 4, -1):
                    test_ddl = _render_compact_table_ddl(
                        table, cols[:n], include_samples=config.include_samples
                    )
                    if current_tokens + estimate_tokens(test_ddl) <= config.token_budget:
                        cols = cols[:n]
                        table_ddl = test_ddl
                        table_tokens = estimate_tokens(table_ddl)
                        break
            if current_tokens + table_tokens > config.token_budget:
                truncated = True
                break

        ddl_parts.append(table_ddl)
        current_tokens += table_tokens
        rendered_tables.append(table)
        rendered_columns.extend(cols)

    # Add join hints
    if join_hints and not truncated:
        hints_text = "\n".join(f"-- JOIN: {h}" for h in join_hints)
        hints_tokens = estimate_tokens(hints_text)
        if current_tokens + hints_tokens <= config.token_budget:
            ddl_parts.append("")
            ddl_parts.append("-- Join hints:")
            ddl_parts.append(hints_text)
            current_tokens += hints_tokens
        else:
            truncated = True

    return PrunedContext(
        ddl="\n".join(ddl_parts),
        tables=tuple(rendered_tables),
        columns=tuple(rendered_columns),
        join_hints=join_hints,
        token_estimate=current_tokens,
        truncated=truncated,
    )


def _render_compact_table_ddl(
    table: IndexedTable,
    columns: list[IndexedColumn],
    *,
    include_samples: bool = True,
) -> str:
    """Render a compact CREATE VIEW for a single table."""
    lines = []

    # Table comment
    if table.table_comment:
        lines.append(f"-- {table.table_name}: {table.table_comment}")
    else:
        lines.append(f"-- {table.table_name}")

    if table.row_count is not None:
        lines.append(f"-- Row count: ~{table.row_count:,}")

    lines.append(f"CREATE VIEW analytics.{table.table_name} (")

    for i, col in enumerate(columns):
        suffix = "," if i < len(columns) - 1 else ""
        not_null = " NOT NULL" if col.not_null else ""
        comment_parts = []
        if col.column_comment:
            comment_parts.append(col.column_comment)
        if include_samples and col.is_low_cardinality and col.sample_values:
            samples = ", ".join(col.sample_values[:5])
            comment_parts.append(f"values: [{samples}]")
        comment = f"  -- {'; '.join(comment_parts)}" if comment_parts else ""
        lines.append(f"    {col.column_name} {col.data_type}{not_null}{suffix}{comment}")

    lines.append(");")
    return "\n".join(lines)


def render_pruned_ddl_for_pipeline(
    question: str,
    app_dsn: str,
    target_dsn: str,
    *,
    prune_config: PruneConfig = DEFAULT_PRUNE_CONFIG,
    retrieval_config: RetrievalConfig | None = None,
    embedding_client: EmbeddingClient | None = None,
) -> tuple[str, SchemaSnapshot, str]:
    """High-level function to get pruned DDL for the pipeline.

    Returns: (pruned_ddl, schema_snapshot, schema_fingerprint)
    """
    from themis_core.index.retrieve import (
        DEFAULT_RETRIEVAL_CONFIG,
        SchemaRetriever,
    )
    from themis_core.schema import introspect_analytics, schema_fingerprint

    # Get latest schema snapshot from target_db
    schema_snapshot = introspect_analytics(target_dsn)
    fp = schema_fingerprint(schema_snapshot)

    # Retrieve relevant tables/columns
    retriever = SchemaRetriever(
        app_dsn,
        embedding_client=embedding_client,
        config=retrieval_config or DEFAULT_RETRIEVAL_CONFIG,
    )
    retrieval = retriever.retrieve(question)

    # Prune and render
    pruned = prune_and_render(retrieval, _load_full_index_snapshot(app_dsn), config=prune_config)

    return pruned.ddl, schema_snapshot, fp


def _load_full_index_snapshot(app_dsn: str) -> SchemaIndexSnapshot:
    """Load the latest full index snapshot from app_db."""

    import psycopg
    from psycopg.rows import dict_row

    with psycopg.connect(app_dsn, row_factory=dict_row) as conn, conn.cursor() as cur:
        # Get latest snapshot
        cur.execute(
            "SELECT id, schema_fingerprint, metadata "
            "FROM schema_index.snapshots "
            "ORDER BY indexed_at DESC LIMIT 1"
        )
        snap_row = cur.fetchone()
        if not snap_row:
            raise RuntimeError("No schema index snapshots found in app_db")
        snapshot_id = snap_row["id"]
        fp = snap_row["schema_fingerprint"]
        metadata = snap_row["metadata"] or {}

        # Load tables
        cur.execute(
            """
            SELECT table_name, table_comment, row_count, ddl, retrieval_doc, embedding
            FROM schema_index.tables WHERE snapshot_id = %s ORDER BY table_name
            """,
            (snapshot_id,),
        )
        tables = tuple(
            IndexedTable(
                table_name=r["table_name"],
                table_comment=r["table_comment"],
                row_count=r["row_count"],
                ddl=r["ddl"],
                retrieval_doc=r["retrieval_doc"],
                embedding=r["embedding"],
            )
            for r in cur.fetchall()
        )

        # Load columns
        cur.execute(
            """
            SELECT t.table_name, c.column_name, c.data_type, c.not_null,
                   c.column_comment, c.is_pii, c.is_low_cardinality,
                   c.sample_values, c.retrieval_doc, c.embedding
            FROM schema_index.columns c
            JOIN schema_index.tables t ON t.id = c.table_id
            WHERE c.snapshot_id = %s
            ORDER BY t.table_name, c.column_name
            """,
            (snapshot_id,),
        )
        columns = tuple(
            IndexedColumn(
                table_name=r["table_name"],
                column_name=r["column_name"],
                data_type=r["data_type"],
                not_null=r["not_null"],
                column_comment=r["column_comment"],
                is_pii=r["is_pii"],
                is_low_cardinality=r["is_low_cardinality"],
                sample_values=tuple(r["sample_values"] or []),
                retrieval_doc=r["retrieval_doc"],
                embedding=r["embedding"],
            )
            for r in cur.fetchall()
        )

        # Load join edges
        cur.execute(
            """
            SELECT from_table, from_column, to_table, to_column,
                   join_type, confidence, source
            FROM schema_index.join_edges WHERE snapshot_id = %s
            """,
            (snapshot_id,),
        )
        join_edges = tuple(
            JoinEdge(
                from_table=r["from_table"],
                from_column=r["from_column"],
                to_table=r["to_table"],
                to_column=r["to_column"],
                join_type=r["join_type"],
                confidence=r["confidence"],
                source=r["source"],
            )
            for r in cur.fetchall()
        )

        return SchemaIndexSnapshot(
            schema_fingerprint=fp,
            tables=tables,
            columns=columns,
            join_edges=join_edges,
            metadata=metadata,
        )
