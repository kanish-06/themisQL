"""Schema index package (M4).

Provides offline introspection, embedding, retrieval, and pruning for
dynamic schema context building.
"""

from themis_core.index.build import IndexBuildError, build_index
from themis_core.index.build import main as build_main
from themis_core.index.drift import (
    DriftError,
    DriftResult,
    check_drift_at_startup,
    check_drift_pre_execution,
    check_schema_drift,
    get_current_schema_fingerprint,
    get_latest_indexed_fingerprint,
)
from themis_core.index.embed import (
    DeterministicHashEmbedder,
    EmbeddingClient,
    OpenAICompatibleEmbedder,
    create_embedding_client,
)
from themis_core.index.graph import (
    ExpandedSchema,
    JoinPath,
    build_join_graph,
    expand_with_bridge_tables,
    find_shortest_join_path,
    get_join_hints,
)
from themis_core.index.introspect import (
    ColumnSample,
    IndexIntrospectionError,
    TableStats,
    introspect_for_indexing,
)
from themis_core.index.introspect import JoinEdge as IntrospectJoinEdge
from themis_core.index.prune import (
    PruneConfig,
    PrunedContext,
    prune_and_render,
    render_pruned_ddl_for_pipeline,
)
from themis_core.index.retrieve import RetrievalConfig, SchemaRetriever, retrieve_schema
from themis_core.index.sanitize import (
    sanitize_comment,
    sanitize_ddl,
    sanitize_sample_value,
    sanitize_sample_values,
)
from themis_core.index.schema import (
    EMBEDDING_DIM,
    IndexedColumn,
    IndexedTable,
    JoinEdge,
    RetrievalResult,
    SchemaIndexSnapshot,
)

__all__ = [
    # Schema models
    "EMBEDDING_DIM",
    "ColumnSample",
    "DeterministicHashEmbedder",
    # Drift detection
    "DriftError",
    "DriftResult",
    # Embeddings
    "EmbeddingClient",
    # Graph
    "ExpandedSchema",
    "IndexBuildError",
    "IndexIntrospectionError",
    "IndexedColumn",
    "IndexedTable",
    "IntrospectJoinEdge",
    "JoinEdge",
    "JoinPath",
    "OpenAICompatibleEmbedder",
    # Pruning
    "PruneConfig",
    "PrunedContext",
    # Retrieval
    "RetrievalConfig",
    "RetrievalResult",
    "SchemaIndexSnapshot",
    "SchemaRetriever",
    "TableStats",
    # Build
    "build_index",
    "build_join_graph",
    "build_main",
    "check_drift_at_startup",
    "check_drift_pre_execution",
    "check_schema_drift",
    "create_embedding_client",
    "expand_with_bridge_tables",
    "find_shortest_join_path",
    "get_current_schema_fingerprint",
    "get_join_hints",
    "get_latest_indexed_fingerprint",
    # Introspection
    "introspect_for_indexing",
    "prune_and_render",
    "render_pruned_ddl_for_pipeline",
    "retrieve_schema",
    # Sanitization
    "sanitize_comment",
    "sanitize_ddl",
    "sanitize_sample_value",
    "sanitize_sample_values",
]
