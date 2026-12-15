-- Run as the schema/view owner after the analytics views exist (the seed loader
-- executes this file after recreating the views). Idempotent.
REVOKE ALL ON SCHEMA analytics FROM PUBLIC;
REVOKE ALL ON SCHEMA analytics FROM ask_readonly;
GRANT USAGE ON SCHEMA analytics TO ask_readonly;

REVOKE ALL ON ALL TABLES IN SCHEMA analytics FROM PUBLIC;
REVOKE ALL ON ALL TABLES IN SCHEMA analytics FROM ask_readonly;
GRANT SELECT ON ALL TABLES IN SCHEMA analytics TO ask_readonly;

-- Future relations created by this owner in analytics should not be exposed to
-- PUBLIC or silently granted to ask_readonly; grants are explicit per release.
ALTER DEFAULT PRIVILEGES IN SCHEMA analytics REVOKE ALL ON TABLES FROM PUBLIC;
