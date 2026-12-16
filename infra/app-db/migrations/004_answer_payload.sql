-- M7 presenters persist the complete answer payload on the single append-only
-- outcome insert. Existing outcome/attempt rows remain immutable via triggers.
-- Null is tolerated for legacy rows written before this migration.

ALTER TABLE audit.outcomes ADD COLUMN IF NOT EXISTS answer_payload jsonb;

INSERT INTO public.schema_migrations (version)
VALUES ('004_answer_payload')
ON CONFLICT (version) DO NOTHING;
