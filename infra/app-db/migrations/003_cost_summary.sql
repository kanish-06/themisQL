-- M6 cost-gate summaries persisted on attempts and outcomes.
-- Idempotent: applied by app-db init mount and the API startup migrator.

ALTER TABLE audit.attempts ADD COLUMN IF NOT EXISTS explain_summary jsonb;
ALTER TABLE audit.outcomes ADD COLUMN IF NOT EXISTS explain_summary jsonb;

INSERT INTO public.schema_migrations (version)
VALUES ('003_cost_summary')
ON CONFLICT (version) DO NOTHING;
