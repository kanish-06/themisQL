#!/usr/bin/env bash
# Creates the ask_readonly role and the target schemas. Safe to run only against
# a fresh database: CREATE ROLE is intentionally not idempotent.
set -Eeuo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SQL_DIR="${THEMIS_SQL_DIR:-${SCRIPT_DIR}/sql}"
ROLE_SETTINGS_FILE="${THEMIS_ROLE_SETTINGS_FILE:-${SCRIPT_DIR}/role_settings.env}"

if [[ -z "${ASK_READONLY_STATEMENT_TIMEOUT:-}" && -f "${ROLE_SETTINGS_FILE}" ]]; then
    # shellcheck disable=SC1090
    source "${ROLE_SETTINGS_FILE}"
fi

: "${POSTGRES_USER:?POSTGRES_USER must be set}"
: "${POSTGRES_DB:?POSTGRES_DB must be set}"
: "${ASK_READONLY_PASSWORD:?ASK_READONLY_PASSWORD must be set}"
: "${ASK_READONLY_STATEMENT_TIMEOUT:?ASK_READONLY_STATEMENT_TIMEOUT must be set}"

psql -v ON_ERROR_STOP=1 \
    --username "${POSTGRES_USER}" \
    --dbname "${POSTGRES_DB}" \
    -v readonly_password="${ASK_READONLY_PASSWORD}" \
    -v statement_timeout="${ASK_READONLY_STATEMENT_TIMEOUT}" \
    -f "${SQL_DIR}/10_roles.sql"

psql -v ON_ERROR_STOP=1 \
    --username "${POSTGRES_USER}" \
    --dbname "${POSTGRES_DB}" \
    -f "${SQL_DIR}/20_schemas.sql"
