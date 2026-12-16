"""Offline schema indexer CLI and build logic (M4).

Introspects target_db, sanitizes, embeds, and stores schema index in app_db.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from typing import Any

import psycopg

from themis_core.index.embed import EmbeddingClient, create_embedding_client
from themis_core.index.introspect import (
    IndexIntrospectionError,
    introspect_for_indexing,
)
from themis_core.index.sanitize import sanitize_comment, sanitize_ddl, sanitize_sample_values
from themis_core.index.schema import (
    EMBEDDING_DIM,
    IndexedColumn,
    IndexedTable,
    SchemaIndexSnapshot,
)
from themis_core.index.schema import JoinEdge as SchemaJoinEdge
from themis_core.schema import SchemaSnapshot, render_full_ddl, schema_fingerprint


class IndexBuildError(RuntimeError):
    """Raised when index building fails."""


def build_retrieval_doc_table(
    view_name: str, comment: str | None, row_count: int | None, columns: list[dict[str, Any]]
) -> str:
    """Build a retrieval document for a table/view."""
    parts = [f"Table: {view_name}"]
    if comment:
        parts.append(f"Description: {comment}")
    if row_count is not None:
        parts.append(f"Row count: ~{row_count:,}")
    parts.append("Columns:")
    for col in columns:
        col_desc = f"  - {col['name']} ({col['type']})"
        if col.get("not_null"):
            col_desc += " NOT NULL"
        if col.get("comment"):
            col_desc += f" -- {col['comment']}"
        if col.get("sample_values"):
            samples = ", ".join(col["sample_values"][:5])
            col_desc += f" [e.g., {samples}]"
        parts.append(col_desc)
    return "\n".join(parts)


def build_retrieval_doc_column(
    table_name: str,
    column_name: str,
    data_type: str,
    not_null: bool,
    comment: str | None,
    sample_values: tuple[str, ...],
    is_pii: bool,
    is_low_cardinality: bool,
) -> str:
    """Build a retrieval document for a column."""
    parts = [f"Column: {table_name}.{column_name}"]
    parts.append(f"Type: {data_type}")
    if not_null:
        parts.append("NOT NULL")
    if comment:
        parts.append(f"Description: {comment}")
    if is_pii:
        parts.append("PII: true (excluded from sampling)")
    if is_low_cardinality and sample_values:
        parts.append(f"Sample values: {', '.join(sample_values)}")
    elif is_low_cardinality:
        parts.append("Low cardinality (no samples captured)")
    return "\n".join(parts)


def build_index(
    target_dsn: str,
    app_dsn: str,
    *,
    embedding_client: EmbeddingClient | None = None,
    connect_timeout: int = 5,
) -> SchemaIndexSnapshot:
    """Build the complete schema index and store it in app_db.

    Returns the built SchemaIndexSnapshot.
    """
    if embedding_client is None:
        embedding_client = create_embedding_client(provider="deterministic")

    if embedding_client.dimension != EMBEDDING_DIM:
        raise IndexBuildError(
            f"Embedding dimension mismatch: client={embedding_client.dimension}, "
            f"expected={EMBEDDING_DIM}"
        )

    # 1. Introspect target_db
    try:
        snapshot, table_stats, column_samples, join_edges = introspect_for_indexing(
            target_dsn,
            connect_timeout=connect_timeout,
        )
    except IndexIntrospectionError as exc:
        raise IndexBuildError(f"Introspection failed: {exc}") from exc

    # 2. Compute schema fingerprint
    fp = schema_fingerprint(snapshot)

    # 3. Sanitize and prepare table documents
    table_docs: list[tuple[str, str, str]] = []  # (table_name, retrieval_doc, ddl)
    table_columns_map: dict[str, list[dict[str, Any]]] = {}

    for view in snapshot.views:
        columns_data = []
        for col in view.columns:
            # Find matching sample
            sample = next(
                (s for s in column_samples if s.column_name == f"{view.name}.{col.name}"),
                None,
            )
            sample_values = sample.values if sample and sample.is_low_cardinality else ()
            is_pii = col.name.lower() in {"email", "first_name", "last_name"}
            is_low_card = sample.is_low_cardinality if sample else False

            columns_data.append(
                {
                    "name": col.name,
                    "type": col.data_type,
                    "not_null": col.not_null,
                    "comment": sanitize_comment(col.comment),
                    "sample_values": sanitize_sample_values(sample_values),
                    "is_pii": is_pii,
                    "is_low_cardinality": is_low_card,
                }
            )

        table_columns_map[view.name] = columns_data

        # Build table retrieval doc
        table_stat = next((t for t in table_stats if t.view_name == view.name), None)
        retrieval_doc = build_retrieval_doc_table(
            view.name,
            sanitize_comment(view.comment),
            table_stat.row_count if table_stat else None,
            columns_data,
        )

        # Render and sanitize DDL for this view
        view_ddl = render_full_ddl(SchemaSnapshot(views=(view,)))
        sanitized_ddl = sanitize_ddl(view_ddl)

        table_docs.append((view.name, retrieval_doc, sanitized_ddl))

    # 4. Sanitize and prepare column documents
    column_docs: list[
        tuple[str, str, str, dict[str, Any]]
    ] = []  # (table_name, column_name, retrieval_doc, metadata)
    for view in snapshot.views:
        for col in view.columns:
            sample = next(
                (s for s in column_samples if s.column_name == f"{view.name}.{col.name}"),
                None,
            )
            sample_values = sample.values if sample and sample.is_low_cardinality else ()
            is_pii = col.name.lower() in {"email", "first_name", "last_name"}
            is_low_card = sample.is_low_cardinality if sample else False

            retrieval_doc = build_retrieval_doc_column(
                view.name,
                col.name,
                col.data_type,
                col.not_null,
                sanitize_comment(col.comment),
                sanitize_sample_values(sample_values),
                is_pii,
                is_low_card,
            )

            column_docs.append(
                (
                    view.name,
                    col.name,
                    retrieval_doc,
                    {
                        "data_type": col.data_type,
                        "not_null": col.not_null,
                        "comment": sanitize_comment(col.comment),
                        "is_pii": is_pii,
                        "is_low_cardinality": is_low_card,
                        "sample_values": sanitize_sample_values(sample_values),
                    },
                )
            )

    # 5. Generate embeddings in batches
    table_texts = [doc for _, doc, _ in table_docs]
    column_texts = [doc for _, _, doc, _ in column_docs]

    table_embeddings = embedding_client.embed(table_texts)
    column_embeddings = embedding_client.embed(column_texts)

    # 6. Store in app_db
    with psycopg.connect(app_dsn, autocommit=True) as conn, conn.cursor() as cur:
        # Insert snapshot record
        cur.execute(
            """
            INSERT INTO schema_index.snapshots
                (schema_fingerprint, table_count, column_count, metadata)
            VALUES (%s, %s, %s, %s)
            RETURNING id
            """,
            (fp, len(table_docs), len(column_docs), json.dumps({"indexer_version": "1.0"})),
        )
        row = cur.fetchone()
        if row is None:
            raise IndexBuildError("Failed to insert snapshot record")
        snapshot_id = row[0]

        # Insert tables
        table_id_map: dict[str, int] = {}
        for (table_name, retrieval_doc, ddl), embedding in zip(
            table_docs, table_embeddings, strict=False
        ):
            cur.execute(
                """
                INSERT INTO schema_index.tables
                    (snapshot_id, table_name, table_comment, row_count, ddl,
                     retrieval_doc, embedding)
                VALUES (%s, %s, %s, %s, %s, %s, %s)
                RETURNING id
                """,
                (
                    snapshot_id,
                    table_name,
                    sanitize_comment(
                        next(v.comment for v in snapshot.views if v.name == table_name)
                    ),
                    next((t.row_count for t in table_stats if t.view_name == table_name), None),
                    ddl,
                    retrieval_doc,
                    embedding,
                ),
            )
            row = cur.fetchone()
            if row is None:
                raise IndexBuildError(f"Failed to insert table {table_name}")
            table_id_map[table_name] = row[0]

        # Insert columns
        for (table_name, column_name, retrieval_doc, meta), embedding in zip(
            column_docs, column_embeddings, strict=False
        ):
            table_id = table_id_map[table_name]
            cur.execute(
                """
                INSERT INTO schema_index.columns
                    (snapshot_id, table_id, column_name, data_type, not_null,
                     column_comment, is_pii, is_low_cardinality, sample_values,
                     retrieval_doc, embedding)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                """,
                (
                    snapshot_id,
                    table_id,
                    column_name,
                    meta["data_type"],
                    meta["not_null"],
                    meta["comment"],
                    meta["is_pii"],
                    meta["is_low_cardinality"],
                    list(meta["sample_values"]),
                    retrieval_doc,
                    embedding,
                ),
            )

        # Insert join edges
        for edge in join_edges:
            cur.execute(
                """
                INSERT INTO schema_index.join_edges
                    (snapshot_id, from_table, from_column, to_table, to_column,
                     join_type, confidence, source)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
                ON CONFLICT (snapshot_id, from_table, from_column, to_table, to_column)
                DO NOTHING
                """,
                (
                    snapshot_id,
                    edge.from_table,
                    edge.from_column,
                    edge.to_table,
                    edge.to_column,
                    edge.join_type,
                    edge.confidence,
                    edge.source,
                ),
            )

    # 7. Return built snapshot for verification
    indexed_tables = tuple(
        IndexedTable(
            table_name=name,
            table_comment=sanitize_comment(
                next(v.comment for v in snapshot.views if v.name == name)
            ),
            row_count=next((t.row_count for t in table_stats if t.view_name == name), None),
            ddl=ddl,
            retrieval_doc=doc,
            embedding=emb,
        )
        for (name, doc, ddl), emb in zip(table_docs, table_embeddings, strict=False)
    )

    indexed_columns = tuple(
        IndexedColumn(
            table_name=table_name,
            column_name=column_name,
            data_type=meta["data_type"],
            not_null=meta["not_null"],
            column_comment=meta["comment"],
            is_pii=meta["is_pii"],
            is_low_cardinality=meta["is_low_cardinality"],
            sample_values=tuple(meta["sample_values"]),
            retrieval_doc=doc,
            embedding=emb,
        )
        for (table_name, column_name, doc, meta), emb in zip(
            column_docs, column_embeddings, strict=False
        )
    )

    schema_edges = tuple(
        SchemaJoinEdge(
            from_table=e.from_table,
            from_column=e.from_column,
            to_table=e.to_table,
            to_column=e.to_column,
            join_type=e.join_type,
            confidence=e.confidence,
            source=e.source,
        )
        for e in join_edges
    )

    return SchemaIndexSnapshot(
        schema_fingerprint=fp,
        tables=indexed_tables,
        columns=indexed_columns,
        join_edges=schema_edges,
        metadata={"indexer_version": "1.0"},
    )


def _build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="themisQL offline schema indexer (M4)",
    )
    parser.add_argument(
        "--target-dsn",
        default=os.environ.get("TARGET_DATABASE_URL"),
        help="Target database DSN (analytics views)",
    )
    parser.add_argument(
        "--app-dsn",
        default=os.environ.get("APP_DATABASE_URL"),
        help="App database DSN (schema_index tables)",
    )
    parser.add_argument(
        "--embedding-provider",
        choices=["deterministic", "openai_compatible"],
        default="deterministic",
        help="Embedding provider to use",
    )
    parser.add_argument(
        "--embedding-model",
        help="Embedding model name (for openai_compatible)",
    )
    parser.add_argument(
        "--embedding-base-url",
        help="Base URL for OpenAI-compatible endpoint",
    )
    parser.add_argument(
        "--embedding-api-key",
        help="API key for OpenAI-compatible endpoint",
    )
    parser.add_argument(
        "--connect-timeout",
        type=int,
        default=5,
        help="Connection timeout in seconds",
    )
    parser.add_argument(
        "--verify-only",
        action="store_true",
        help="Only verify the index exists, don't rebuild",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = _build_arg_parser()
    args = parser.parse_args(argv)

    if not args.target_dsn:
        parser.error("--target-dsn or TARGET_DATABASE_URL required")
    if not args.app_dsn:
        parser.error("--app-dsn or APP_DATABASE_URL required")

    embedding_client = create_embedding_client(
        provider=args.embedding_provider,
        model=args.embedding_model,
        base_url=args.embedding_base_url,
        api_key=args.embedding_api_key,
    )

    try:
        if args.verify_only:
            # Just verify the app_db has the schema_index tables
            with psycopg.connect(args.app_dsn) as conn, conn.cursor() as cur:
                cur.execute("SELECT COUNT(*) FROM schema_index.snapshots")
                row = cur.fetchone()
                count = row[0] if row is not None else 0
                print(f"Found {count} indexed snapshots in app_db")
            return 0

        result = build_index(
            target_dsn=args.target_dsn,
            app_dsn=args.app_dsn,
            embedding_client=embedding_client,
            connect_timeout=args.connect_timeout,
        )
        print(f"Index built successfully. Fingerprint: {result.schema_fingerprint[:16]}...")
        print(
            f"Tables: {len(result.tables)}, "
            f"Columns: {len(result.columns)}, "
            f"Join edges: {len(result.join_edges)}"
        )
        return 0
    except IndexBuildError as exc:
        print(f"Index build failed: {exc}", file=sys.stderr)
        return 1
    except Exception as exc:
        print(f"Unexpected error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
