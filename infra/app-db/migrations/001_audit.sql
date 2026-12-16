-- M3 append-only audit store.
--
-- This file is applied both by the app-db init mount and by the API startup
-- migrator, so every statement is idempotent. The request/event/attempt/outcome
-- tables reject UPDATE and DELETE through triggers; terminal state lives in a
-- separate outcomes row instead of mutating the request row.

CREATE SCHEMA IF NOT EXISTS audit;

CREATE TABLE IF NOT EXISTS public.schema_migrations (
    version text PRIMARY KEY,
    applied_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS audit.requests (
    request_id uuid PRIMARY KEY,
    question text NOT NULL,
    config jsonb NOT NULL,
    schema_mode text NOT NULL,
    schema_fingerprint text NOT NULL,
    prompt_hash text NOT NULL,
    model text NOT NULL,
    base_url_host text NOT NULL,
    statement_timeout text NOT NULL,
    max_rows integer NOT NULL CHECK (max_rows > 0),
    created_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS audit.events (
    request_id uuid NOT NULL REFERENCES audit.requests(request_id),
    seq integer NOT NULL CHECK (seq > 0),
    from_state text,
    to_state text NOT NULL,
    attempt_number integer,
    detail text NOT NULL DEFAULT '',
    security_event boolean NOT NULL DEFAULT false,
    payload jsonb NOT NULL DEFAULT '{}'::jsonb,
    occurred_at timestamptz NOT NULL,
    PRIMARY KEY (request_id, seq)
);

CREATE TABLE IF NOT EXISTS audit.attempts (
    request_id uuid NOT NULL REFERENCES audit.requests(request_id),
    attempt_number integer NOT NULL CHECK (attempt_number > 0),
    prompt_hash text NOT NULL,
    raw_sql text,
    validated_sql text,
    failure_class text,
    sanitized_error text,
    guardrail_report jsonb,
    latency_ms double precision,
    prompt_tokens integer CHECK (prompt_tokens IS NULL OR prompt_tokens >= 0),
    completion_tokens integer CHECK (completion_tokens IS NULL OR completion_tokens >= 0),
    sql_fingerprint text,
    security_event boolean NOT NULL DEFAULT false,
    llm_latency_ms double precision,
    execution_latency_ms double precision,
    created_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (request_id, attempt_number)
);

CREATE TABLE IF NOT EXISTS audit.outcomes (
    request_id uuid PRIMARY KEY REFERENCES audit.requests(request_id),
    terminal_state text NOT NULL,
    status text NOT NULL,
    error_code text,
    error_message text,
    warnings jsonb NOT NULL DEFAULT '[]'::jsonb,
    security_event boolean NOT NULL DEFAULT false,
    total_latency_ms double precision,
    llm_latency_ms double precision,
    execution_latency_ms double precision,
    row_count integer,
    truncated boolean NOT NULL DEFAULT false,
    columns jsonb NOT NULL DEFAULT '[]'::jsonb,
    completed_at timestamptz NOT NULL DEFAULT now()
);

CREATE INDEX IF NOT EXISTS audit_events_request_seq_idx
    ON audit.events (request_id, seq);
CREATE INDEX IF NOT EXISTS audit_attempts_request_attempt_idx
    ON audit.attempts (request_id, attempt_number);

CREATE OR REPLACE FUNCTION audit.reject_mutation()
RETURNS trigger
LANGUAGE plpgsql
AS $$
BEGIN
    RAISE EXCEPTION 'audit.% is append-only', TG_TABLE_NAME
        USING ERRCODE = '55000';
END;
$$;

DROP TRIGGER IF EXISTS audit_requests_no_update_delete ON audit.requests;
CREATE TRIGGER audit_requests_no_update_delete
    BEFORE UPDATE OR DELETE ON audit.requests
    FOR EACH ROW EXECUTE FUNCTION audit.reject_mutation();

DROP TRIGGER IF EXISTS audit_events_no_update_delete ON audit.events;
CREATE TRIGGER audit_events_no_update_delete
    BEFORE UPDATE OR DELETE ON audit.events
    FOR EACH ROW EXECUTE FUNCTION audit.reject_mutation();

DROP TRIGGER IF EXISTS audit_attempts_no_update_delete ON audit.attempts;
CREATE TRIGGER audit_attempts_no_update_delete
    BEFORE UPDATE OR DELETE ON audit.attempts
    FOR EACH ROW EXECUTE FUNCTION audit.reject_mutation();

DROP TRIGGER IF EXISTS audit_outcomes_no_update_delete ON audit.outcomes;
CREATE TRIGGER audit_outcomes_no_update_delete
    BEFORE UPDATE OR DELETE ON audit.outcomes
    FOR EACH ROW EXECUTE FUNCTION audit.reject_mutation();

INSERT INTO public.schema_migrations (version)
VALUES ('001_audit')
ON CONFLICT (version) DO NOTHING;
