"""Hybrid retrieval (BM25 + vector similarity) over schema index (M4)."""

from __future__ import annotations

import math
from collections import defaultdict
from dataclasses import dataclass

import psycopg
from pgvector.psycopg import register_vector
from psycopg.rows import dict_row
from rank_bm25 import BM25Okapi  # type: ignore[import-untyped]

from themis_core.index.embed import EmbeddingClient, create_embedding_client
from themis_core.index.schema import EMBEDDING_DIM, IndexedColumn, IndexedTable, RetrievalResult


@dataclass(frozen=True, slots=True)
class RetrievalConfig:
    """Configuration for hybrid retrieval."""

    # BM25 weight in hybrid score (0-1)
    bm25_weight: float = 0.5
    # Vector similarity weight (0-1)
    vector_weight: float = 0.5
    # Number of candidates to fetch from each method before reranking
    candidate_k: int = 50
    # Final number of tables to return
    final_table_k: int = 12
    # Final number of columns to return
    final_column_k: int = 24
    # Minimum score threshold (below this, widen k)
    min_score_threshold: float = 0.1
    # Token budget for rendered context
    token_budget: int = 8000


DEFAULT_RETRIEVAL_CONFIG = RetrievalConfig()


class SchemaRetriever:
    """Hybrid retriever over indexed schema tables and columns."""

    def __init__(
        self,
        app_dsn: str,
        *,
        embedding_client: EmbeddingClient | None = None,
        config: RetrievalConfig = DEFAULT_RETRIEVAL_CONFIG,
    ) -> None:
        self._app_dsn = app_dsn
        self._embedding_client = embedding_client or create_embedding_client(
            provider="deterministic"
        )
        self._config = config

        if self._embedding_client.dimension != EMBEDDING_DIM:
            raise ValueError(
                f"Embedding dimension mismatch: "
                f"{self._embedding_client.dimension} != {EMBEDDING_DIM}"
            )

    def retrieve(
        self,
        question: str,
        *,
        snapshot_id: int | None = None,
        config: RetrievalConfig | None = None,
    ) -> RetrievalResult:
        """Retrieve relevant tables and columns for a question."""
        cfg = config or self._config

        # Get latest snapshot if not specified
        if snapshot_id is None:
            snapshot_id = self._get_latest_snapshot_id()
            if snapshot_id is None:
                return RetrievalResult(tables=[], columns=[], scores={})

        # Load indexed data for snapshot
        tables, columns = self._load_snapshot_data(snapshot_id)
        if not tables:
            return RetrievalResult(tables=[], columns=[], scores={})

        # Build BM25 indices
        table_bm25, column_bm25 = self._build_bm25_indices(tables, columns)

        # Get query embedding
        query_embedding = self._embedding_client.embed([question])[0]

        # Retrieve candidates
        table_candidates = self._retrieve_tables(
            question, query_embedding, tables, table_bm25, cfg.candidate_k
        )
        column_candidates = self._retrieve_columns(
            question, query_embedding, columns, column_bm25, cfg.candidate_k
        )

        # Rerank and select final
        final_tables, final_columns, scores = self._rerank_and_select(
            table_candidates, column_candidates, cfg
        )

        # Dynamic k-widening if scores are weak
        if self._scores_weak(scores, cfg):
            widened = self._widen_retrieval(
                question, query_embedding, tables, columns, table_bm25, column_bm25, cfg
            )
            if widened:
                final_tables, final_columns, scores = widened

        return RetrievalResult(
            tables=final_tables,
            columns=final_columns,
            scores=scores,
        )

    def _get_latest_snapshot_id(self) -> int | None:
        with psycopg.connect(self._app_dsn, autocommit=True) as conn:
            register_vector(conn)
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT id FROM schema_index.snapshots ORDER BY indexed_at DESC LIMIT 1"
                )
                row = cur.fetchone()
                return row[0] if row else None

    def _load_snapshot_data(
        self, snapshot_id: int
    ) -> tuple[list[IndexedTable], list[IndexedColumn]]:
        conn = psycopg.connect(self._app_dsn, row_factory=dict_row)
        try:
            register_vector(conn)
            cur = conn.cursor()
            try:
                # Load tables
                cur.execute(
                    """
                        SELECT table_name, table_comment, row_count, ddl, retrieval_doc, embedding
                        FROM schema_index.tables
                        WHERE snapshot_id = %s
                        ORDER BY table_name
                        """,
                    (snapshot_id,),
                )
                tables = [
                    IndexedTable(
                        table_name=row["table_name"],
                        table_comment=row["table_comment"],
                        row_count=row["row_count"],
                        ddl=row["ddl"],
                        retrieval_doc=row["retrieval_doc"],
                        embedding=row["embedding"],
                    )
                    for row in cur.fetchall()
                ]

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
                columns = [
                    IndexedColumn(
                        table_name=row["table_name"],
                        column_name=row["column_name"],
                        data_type=row["data_type"],
                        not_null=row["not_null"],
                        column_comment=row["column_comment"],
                        is_pii=row["is_pii"],
                        is_low_cardinality=row["is_low_cardinality"],
                        sample_values=tuple(row["sample_values"] or []),
                        retrieval_doc=row["retrieval_doc"],
                        embedding=row["embedding"],
                    )
                    for row in cur.fetchall()
                ]

                return tables, columns
            finally:
                cur.close()
        finally:
            conn.close()

    def _build_bm25_indices(
        self, tables: list[IndexedTable], columns: list[IndexedColumn]
    ) -> tuple[BM25Okapi, BM25Okapi]:
        # Tokenize retrieval docs for BM25
        table_corpus = [self._tokenize(t.retrieval_doc) for t in tables]
        column_corpus = [self._tokenize(c.retrieval_doc) for c in columns]

        table_bm25 = BM25Okapi(table_corpus) if table_corpus else None
        column_bm25 = BM25Okapi(column_corpus) if column_corpus else None

        return table_bm25, column_bm25

    def _tokenize(self, text: str) -> list[str]:
        # Simple whitespace + punctuation tokenization
        import re

        return re.findall(r"\w+", text.lower())

    def _retrieve_tables(
        self,
        question: str,
        query_embedding: list[float],
        tables: list[IndexedTable],
        bm25: BM25Okapi | None,
        k: int,
    ) -> list[tuple[IndexedTable, float]]:
        """Retrieve top-k tables using hybrid BM25 + vector."""
        if not tables:
            return []

        scores: list[tuple[IndexedTable, float]] = []

        # BM25 scores
        bm25_scores: dict[int, float] = {}
        if bm25:
            query_tokens = self._tokenize(question)
            bm25_raw = bm25.get_scores(query_tokens)
            # Normalize to [0, 1]
            max_bm25 = max(bm25_raw) if len(bm25_raw) > 0 else 1.0
            if max_bm25 > 0:
                bm25_scores = {i: s / max_bm25 for i, s in enumerate(bm25_raw)}

        # Vector similarity scores (cosine)
        vector_scores: dict[int, float] = {}
        for i, table in enumerate(tables):
            sim = self._cosine_similarity(query_embedding, table.embedding)
            vector_scores[i] = max(0.0, sim)  # Clamp to [0, 1]

        # Combine scores
        for i, table in enumerate(tables):
            bm25_s = bm25_scores.get(i, 0.0)
            vec_s = vector_scores.get(i, 0.0)
            hybrid = self._config.bm25_weight * bm25_s + self._config.vector_weight * vec_s
            scores.append((table, hybrid))

        # Sort by score descending
        scores.sort(key=lambda x: x[1], reverse=True)
        return scores[:k]

    def _retrieve_columns(
        self,
        question: str,
        query_embedding: list[float],
        columns: list[IndexedColumn],
        bm25: BM25Okapi | None,
        k: int,
    ) -> list[tuple[IndexedColumn, float]]:
        """Retrieve top-k columns using hybrid BM25 + vector."""
        if not columns:
            return []

        scores: list[tuple[IndexedColumn, float]] = []

        bm25_scores: dict[int, float] = {}
        if bm25:
            query_tokens = self._tokenize(question)
            bm25_raw = bm25.get_scores(query_tokens)
            max_bm25 = max(bm25_raw) if len(bm25_raw) > 0 else 1.0
            if max_bm25 > 0:
                bm25_scores = {i: s / max_bm25 for i, s in enumerate(bm25_raw)}

        vector_scores: dict[int, float] = {}
        for i, col in enumerate(columns):
            sim = self._cosine_similarity(query_embedding, col.embedding)
            vector_scores[i] = max(0.0, sim)

        for i, col in enumerate(columns):
            bm25_s = bm25_scores.get(i, 0.0)
            vec_s = vector_scores.get(i, 0.0)
            hybrid = self._config.bm25_weight * bm25_s + self._config.vector_weight * vec_s
            scores.append((col, hybrid))

        scores.sort(key=lambda x: x[1], reverse=True)
        return scores[:k]

    def _rerank_and_select(
        self,
        table_candidates: list[tuple[IndexedTable, float]],
        column_candidates: list[tuple[IndexedColumn, float]],
        cfg: RetrievalConfig,
    ) -> tuple[list[IndexedTable], list[IndexedColumn], dict[str, float]]:
        """Select final tables and columns within budget."""
        scores: dict[str, float] = {}

        # Select tables
        final_tables = [t for t, _ in table_candidates[: cfg.final_table_k]]
        for t, s in table_candidates[: cfg.final_table_k]:
            scores[f"table:{t.table_name}"] = s

        # Select columns - prefer columns from selected tables
        selected_table_names = {t.table_name for t in final_tables}
        table_columns: dict[str, list[tuple[IndexedColumn, float]]] = defaultdict(list)
        for col, s in column_candidates:
            table_columns[col.table_name].append((col, s))

        final_columns: list[IndexedColumn] = []
        # First, columns from selected tables
        for table_name in selected_table_names:
            for col, s in table_columns.get(table_name, []):
                if len(final_columns) >= cfg.final_column_k:
                    break
                final_columns.append(col)
                scores[f"column:{table_name}.{col.column_name}"] = s

        # Then, top columns from other tables if budget remains
        if len(final_columns) < cfg.final_column_k:
            for col, s in column_candidates:
                if col.table_name in selected_table_names:
                    continue
                if len(final_columns) >= cfg.final_column_k:
                    break
                if col not in final_columns:
                    final_columns.append(col)
                    scores[f"column:{col.table_name}.{col.column_name}"] = s

        return final_tables, final_columns, scores

    def _scores_weak(self, scores: dict[str, float], cfg: RetrievalConfig) -> bool:
        """Check if top scores are weak or tied, indicating need to widen."""
        if not scores:
            return True
        sorted_scores = sorted(scores.values(), reverse=True)
        top_score = sorted_scores[0]
        if top_score < cfg.min_score_threshold:
            return True
        # Check for ties at the top
        return bool(len(sorted_scores) > 1 and abs(sorted_scores[0] - sorted_scores[1]) < 0.01)

    def _widen_retrieval(
        self,
        question: str,
        query_embedding: list[float],
        tables: list[IndexedTable],
        columns: list[IndexedColumn],
        table_bm25: BM25Okapi | None,
        column_bm25: BM25Okapi | None,
        cfg: RetrievalConfig,
    ) -> tuple[list[IndexedTable], list[IndexedColumn], dict[str, float]] | None:
        """Widen retrieval by increasing candidate_k and final_k."""
        widened_cfg = RetrievalConfig(
            bm25_weight=cfg.bm25_weight,
            vector_weight=cfg.vector_weight,
            candidate_k=cfg.candidate_k * 2,
            final_table_k=min(cfg.final_table_k + 4, len(tables)),
            final_column_k=min(cfg.final_column_k + 8, len(columns)),
            min_score_threshold=cfg.min_score_threshold,
            token_budget=cfg.token_budget,
        )

        table_candidates = self._retrieve_tables(
            question, query_embedding, tables, table_bm25, widened_cfg.candidate_k
        )
        column_candidates = self._retrieve_columns(
            question, query_embedding, columns, column_bm25, widened_cfg.candidate_k
        )

        return self._rerank_and_select(table_candidates, column_candidates, widened_cfg)

    @staticmethod
    def _cosine_similarity(a: list[float] | object, b: list[float] | object) -> float:
        """Compute cosine similarity between two vectors.

        Handles both plain lists and pgvector's Vector type.
        """

        def to_list(v: list[float] | object) -> list[float]:
            if isinstance(v, list):
                return v
            # pgvector Vector has to_list() method
            if hasattr(v, "to_list"):
                return v.to_list()  # type: ignore[no-any-return]
            if hasattr(v, "tolist"):
                return v.tolist()  # type: ignore[no-any-return]
            if hasattr(v, "__iter__"):
                try:
                    return list(v)
                except TypeError:
                    pass
            # Fallback: try to convert via numpy if available
            try:
                import numpy as np

                return np.asarray(v).tolist()  # type: ignore[no-any-return]
            except Exception:  # noqa: S110
                pass
            # Last resort: manual iteration
            return [x for x in v]  # type: ignore[attr-defined]

        a_list: list[float] = to_list(a)
        b_list: list[float] = to_list(b)
        dot = sum(x * y for x, y in zip(a_list, b_list, strict=False))
        norm_a = math.sqrt(sum(x * x for x in a_list))
        norm_b = math.sqrt(sum(y * y for y in b_list))
        if norm_a == 0 or norm_b == 0:
            return 0.0
        return dot / (norm_a * norm_b)


def retrieve_schema(
    question: str,
    app_dsn: str,
    *,
    embedding_client: EmbeddingClient | None = None,
    config: RetrievalConfig = DEFAULT_RETRIEVAL_CONFIG,
    snapshot_id: int | None = None,
) -> RetrievalResult:
    """Convenience function for one-shot retrieval."""
    retriever = SchemaRetriever(app_dsn, embedding_client=embedding_client, config=config)
    return retriever.retrieve(question, snapshot_id=snapshot_id, config=config)
