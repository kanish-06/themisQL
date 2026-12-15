"""Prove the read-only role boundary is privilege-based, not just GUC defaults."""

from __future__ import annotations

from typing import Any

import psycopg
import pytest
from integration_support import ROLE_SETTINGS, SeededTargetDb

pytestmark = pytest.mark.integration


def _assert_privilege_denied(connection: psycopg.Connection[Any], statement: str) -> None:
    with pytest.raises(psycopg.errors.InsufficientPrivilege) as excinfo:
        connection.execute(statement)
    assert excinfo.value.sqlstate == "42501"


def test_role_attributes_and_session_settings(seeded_target_db: SeededTargetDb) -> None:
    with (
        psycopg.connect(seeded_target_db.admin_dsn, autocommit=True) as admin,
        psycopg.connect(seeded_target_db.readonly_dsn, autocommit=True) as readonly,
    ):
        role = admin.execute(
            "SELECT rolsuper, rolcreatedb, rolcreaterole, rolcanlogin, "
            "rolreplication, rolbypassrls, rolinherit, rolconnlimit "
            "FROM pg_roles WHERE rolname = 'ask_readonly'"
        ).fetchone()
        assert role == (False, False, False, True, False, False, False, 10)

        settings = readonly.execute(
            "SELECT current_setting('default_transaction_read_only'), "
            "current_setting('statement_timeout'), "
            "current_setting('lock_timeout'), "
            "current_setting('idle_in_transaction_session_timeout'), "
            "current_setting('temp_file_limit'), "
            "current_setting('work_mem'), "
            "current_setting('search_path')"
        ).fetchone()
        assert settings == (
            "on",
            ROLE_SETTINGS.statement_timeout,
            "1s",
            "5s",
            "64MB",
            "8MB",
            "analytics, pg_catalog",
        )


def test_only_analytics_views_are_granted(seeded_target_db: SeededTargetDb) -> None:
    with psycopg.connect(seeded_target_db.admin_dsn, autocommit=True) as admin:
        privileges = admin.execute(
            "SELECT "
            "has_database_privilege('ask_readonly', current_database(), 'CONNECT'), "
            "has_database_privilege('ask_readonly', current_database(), 'TEMP'), "
            "has_database_privilege('ask_readonly', current_database(), 'CREATE'), "
            "has_schema_privilege('ask_readonly', 'warehouse', 'USAGE'), "
            "has_schema_privilege('ask_readonly', 'analytics', 'USAGE'), "
            "has_schema_privilege('ask_readonly', 'public', 'USAGE'), "
            "has_table_privilege('ask_readonly', 'analytics.orders', 'SELECT'), "
            "has_table_privilege('ask_readonly', 'analytics.orders', 'INSERT'), "
            "has_table_privilege('ask_readonly', 'warehouse.orders', 'SELECT')"
        ).fetchone()
        assert privileges == (True, False, False, False, True, False, True, False, False)

        relations = admin.execute(
            "SELECT c.relkind::text, count(*) "
            "FROM pg_class AS c "
            "JOIN pg_namespace AS n ON n.oid = c.relnamespace "
            "WHERE n.nspname = 'analytics' "
            "GROUP BY c.relkind"
        ).fetchall()
        assert relations == [("v", 10)]


def test_can_read_curated_views_but_not_warehouse_tables(
    seeded_target_db: SeededTargetDb,
) -> None:
    with psycopg.connect(seeded_target_db.readonly_dsn, autocommit=True) as readonly:
        row = readonly.execute("SELECT count(*) FROM analytics.orders").fetchone()
        assert row is not None and row[0] == 45_964
        _assert_privilege_denied(readonly, "SELECT count(*) FROM warehouse.orders")


def test_set_read_only_off_still_cannot_write(seeded_target_db: SeededTargetDb) -> None:
    """The GUC default can be reset; the missing privileges still deny every write."""
    with psycopg.connect(seeded_target_db.readonly_dsn, autocommit=True) as readonly:
        assert readonly.execute("SHOW default_transaction_read_only").fetchone() == ("on",)
        readonly.execute("SET default_transaction_read_only = off")
        assert readonly.execute("SHOW default_transaction_read_only").fetchone() == ("off",)

        denied_statements = (
            # Auto-updatable simple view in analytics.
            "INSERT INTO analytics.categories (category_id, category_name, department) "
            "VALUES (999999, 'probe', 'probe')",
            "UPDATE analytics.categories SET category_name = 'probe' WHERE category_id = 1",
            "DELETE FROM analytics.categories WHERE category_id = 1",
            # Raw tables are unreachable without schema USAGE.
            "INSERT INTO warehouse.categories (category_id, category_name, department) "
            "VALUES (999999, 'probe', 'probe')",
            "UPDATE warehouse.categories SET category_name = 'probe' WHERE category_id = 1",
            "DELETE FROM warehouse.categories WHERE category_id = 1",
            # DROP requires ownership and/or schema privileges.
            "DROP VIEW analytics.categories",
            "DROP TABLE warehouse.categories",
            # CREATE is denied in analytics, public and TEMP.
            "CREATE TABLE analytics.m0_write_probe (id integer)",
            "CREATE TABLE public.m0_write_probe (id integer)",
            "CREATE TEMP TABLE m0_write_probe (id integer)",
        )
        for statement in denied_statements:
            _assert_privilege_denied(readonly, statement)

        # Session is still usable after every denial, and the GUC is still off.
        assert readonly.execute("SHOW default_transaction_read_only").fetchone() == ("off",)
        assert readonly.execute("SELECT 1").fetchone() == (1,)
