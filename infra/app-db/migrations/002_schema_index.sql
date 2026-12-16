-- M4 schema index for offline retrieval and drift detection.
-- Applied idempotently by app-db init mount and API startup migrator.

CREATE EXTENSION IF NOT EXISTS vector;

CREATE SCHEMA IF NOT EXISTS schema_index;

-- Shared embedding dimension (must match DeterministicHashEmbedder and retrieve.py)
-- DO NOT CHANGE without a full reindex.
CREATE TABLE IF NOT EXISTS schema_index.meta (
    key text PRIMARY KEY,
    value text NOT NULL
);

INSERT INTO schema_index.meta (key, value)
VALUES ('embedding_dim', '256')
ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value;

-- Fingerprint of the indexed target_db analytics schema.
-- Updated on every successful reindex; compared at startup and pre-execution.
CREATE TABLE IF NOT EXISTS schema_index.snapshots (
    id bigserial PRIMARY KEY,
    schema_fingerprint text NOT NULL,
    indexed_at timestamptz NOT NULL DEFAULT now(),
    table_count int NOT NULL,
    column_count int NOT NULL,
    metadata jsonb NOT NULL DEFAULT '{}'::jsonb
);

CREATE INDEX IF NOT EXISTS schema_index_snapshots_fingerprint_idx
    ON schema_index.snapshots (schema_fingerprint);

-- Indexed table documents (one per analytics view).
CREATE TABLE IF NOT EXISTS schema_index.tables (
    id bigserial PRIMARY KEY,
    snapshot_id bigint NOT NULL REFERENCES schema_index.snapshots (id) ON DELETE CASCADE,
    table_name text NOT NULL,
    table_comment text,
    row_count bigint,
    ddl text NOT NULL,
    retrieval_doc text NOT NULL,
    embedding vector(256) NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (snapshot_id, table_name)
);

CREATE INDEX IF NOT EXISTS schema_index_tables_snapshot_idx
    ON schema_index.tables (snapshot_id);

-- Indexed column documents (one per column in analytics views).
CREATE TABLE IF NOT EXISTS schema_index.columns (
    id bigserial PRIMARY KEY,
    snapshot_id bigint NOT NULL REFERENCES schema_index.snapshots (id) ON DELETE CASCADE,
    table_id bigint NOT NULL REFERENCES schema_index.tables (id) ON DELETE CASCADE,
    column_name text NOT NULL,
    data_type text NOT NULL,
    not_null boolean NOT NULL,
    column_comment text,
    is_pii boolean NOT NULL DEFAULT false,
    is_low_cardinality boolean NOT NULL DEFAULT false,
    sample_values text[] NOT NULL DEFAULT '{}',
    retrieval_doc text NOT NULL,
    embedding vector(256) NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (snapshot_id, table_id, column_name)
);

CREATE INDEX IF NOT EXISTS schema_index_columns_snapshot_idx
    ON schema_index.columns (snapshot_id);
CREATE INDEX IF NOT EXISTS schema_index_columns_table_idx
    ON schema_index.columns (table_id);

-- HNSW vector indexes for similarity search (built after data load).
-- Using cosine distance for embeddings.
CREATE INDEX IF NOT EXISTS schema_index_tables_embedding_idx
    ON schema_index.tables USING hnsw (embedding vector_cosine_ops)
    WITH (m = 16, ef_construction = 64);

CREATE INDEX IF NOT EXISTS schema_index_columns_embedding_idx
    ON schema_index.columns USING hnsw (embedding vector_cosine_ops)
    WITH (m = 16, ef_construction = 64);

-- Derived join edges between analytics views (inferred from *_id naming and base FKs).
CREATE TABLE IF NOT EXISTS schema_index.join_edges (
    id bigserial PRIMARY KEY,
    snapshot_id bigint NOT NULL REFERENCES schema_index.snapshots (id) ON DELETE CASCADE,
    from_table text NOT NULL,
    from_column text NOT NULL,
    to_table text NOT NULL,
    to_column text NOT NULL,
    join_type text NOT NULL DEFAULT 'inner', -- 'inner' or 'left'
    confidence real NOT NULL DEFAULT 1.0,
    source text NOT NULL DEFAULT 'naming', -- 'naming' or 'base_fk'
    created_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (snapshot_id, from_table, from_column, to_table, to_column)
);

CREATE INDEX IF NOT EXISTS schema_index_join_edges_snapshot_idx
    ON schema_index.join_edges (snapshot_id);
CREATE INDEX IF NOT EXISTS schema_index_join_edges_from_idx
    ON schema_index.join_edges (from_table);
CREATE INDEX IF NOT EXISTS schema_index_join_edges_to_idx
    ON schema_index.join_edges (to_table);

INSERT INTO public.schema_migrations (version)
VALUES ('002_schema_index')
ON CONFLICT (version) DO NOTHING;