\set ON_ERROR_STOP on

-- Password and statement_timeout are supplied by bootstrap.sh as psql variables.
CREATE ROLE ask_readonly LOGIN
    NOSUPERUSER
    NOCREATEDB
    NOCREATEROLE
    NOINHERIT
    NOREPLICATION
    NOBYPASSRLS
    CONNECTION LIMIT 10
    PASSWORD :'readonly_password';

ALTER ROLE ask_readonly SET default_transaction_read_only = on;
ALTER ROLE ask_readonly SET statement_timeout = :'statement_timeout';
ALTER ROLE ask_readonly SET lock_timeout = '1s';
ALTER ROLE ask_readonly SET idle_in_transaction_session_timeout = '5s';
ALTER ROLE ask_readonly SET temp_file_limit = '64MB';
ALTER ROLE ask_readonly SET work_mem = '8MB';
ALTER ROLE ask_readonly SET search_path = analytics, pg_catalog;

-- Remove the default PUBLIC privileges on the database (CONNECT, TEMPORARY)
-- and on the public schema, then give ask_readonly only CONNECT.
DO $$
BEGIN
    EXECUTE format('REVOKE ALL ON DATABASE %I FROM PUBLIC', current_database());
    EXECUTE format('GRANT CONNECT ON DATABASE %I TO ask_readonly', current_database());
END
$$;

REVOKE ALL ON SCHEMA public FROM PUBLIC;
REVOKE ALL ON SCHEMA public FROM ask_readonly;
