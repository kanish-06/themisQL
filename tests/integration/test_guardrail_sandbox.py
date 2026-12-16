"""End-to-end PostgreSQL 16 sandbox checks for M2 guardrails.

These tests exercise the two layers that must agree at runtime:

* the database privilege boundary (``ask_readonly`` cannot write even after
  resetting the session-settable ``default_transaction_read_only`` GUC), and
* the AST guardrail -> executor path (validated analytics reads only, clamped
  outermost LIMIT and an enforced statement timeout).
"""

from __future__ import annotations

import psycopg
import pytest
from integration_support import SeededTargetDb
from themis_core.executor import ExecutionError, execute_readonly
from themis_core.guardrails import validate_sql
from themis_core.schema import SchemaSnapshot, introspect_analytics

pytestmark = pytest.mark.integration

WRITE_PROBES = (
    (
        "insert",
        "INSERT INTO analytics.categories (category_id, category_name, department) "
        "VALUES (999999, 'probe', 'probe')",
    ),
    (
        "update",
        "UPDATE analytics.categories SET category_name = 'probe' WHERE category_id = 1",
    ),
    ("delete", "DELETE FROM analytics.categories WHERE category_id = 1"),
    ("drop", "DROP VIEW analytics.categories"),
    ("create", "CREATE TABLE analytics.m2_write_probe (id integer)"),
)


@pytest.mark.parametrize(("operation", "statement"), WRITE_PROBES, ids=[p[0] for p in WRITE_PROBES])
def test_direct_writes_fail_with_42501_after_readonly_turned_off(
    seeded_target_db: SeededTargetDb,
    operation: str,
    statement: str,
) -> None:
    """Privileges, not GUC defaults, deny writes from the read-only role."""

    with psycopg.connect(seeded_target_db.readonly_dsn, autocommit=True) as readonly:
        assert readonly.execute("SHOW default_transaction_read_only").fetchone() == ("on",)
        readonly.execute("SET default_transaction_read_only = off")
        assert readonly.execute("SHOW default_transaction_read_only").fetchone() == ("off",)

        with pytest.raises(psycopg.errors.InsufficientPrivilege) as excinfo:
            readonly.execute(statement)
        assert excinfo.value.sqlstate == "42501", operation

        # The failed write did not poison the session or restore the GUC.
        assert readonly.execute("SHOW default_transaction_read_only").fetchone() == ("off",)
        assert readonly.execute("SELECT count(*) FROM analytics.orders").fetchone() == (45_964,)


def test_validate_then_execute_reads_curated_analytics_views(
    seeded_target_db: SeededTargetDb,
) -> None:
    snapshot: SchemaSnapshot = introspect_analytics(seeded_target_db.readonly_dsn)
    validated = validate_sql(
        "SELECT o.order_id, c.country_code "
        "FROM analytics.orders AS o "
        "JOIN analytics.customers AS c ON c.customer_id = o.customer_id "
        "WHERE o.stat_cd = 'C' "
        "ORDER BY o.order_id",
        snapshot,
        max_rows=7,
    )

    result = execute_readonly(
        seeded_target_db.readonly_dsn,
        validated,
        max_rows=7,
        statement_timeout="3s",
    )

    assert result.columns == ("order_id", "country_code")
    assert result.row_count == 7
    assert result.truncated is False
    assert result.rows == tuple(sorted(result.rows))
    assert validated.report.effective_limit == 7
    assert "LIMIT 7" in validated.sql.upper()


def test_validate_clamps_oversized_limit_before_execution(
    seeded_target_db: SeededTargetDb,
) -> None:
    snapshot = introspect_analytics(seeded_target_db.readonly_dsn)
    validated = validate_sql(
        "SELECT order_id FROM analytics.orders ORDER BY order_id LIMIT 5000",
        snapshot,
        max_rows=4,
    )

    result = execute_readonly(
        seeded_target_db.readonly_dsn,
        validated,
        max_rows=4,
        statement_timeout="3s",
    )

    assert validated.report.original_limit == 5000
    assert validated.report.effective_limit == 4
    assert result.rows == ((1,), (2,), (3,), (4,))
    assert result.truncated is False


def test_validate_then_execute_enforces_statement_timeout(
    seeded_target_db: SeededTargetDb,
) -> None:
    snapshot = introspect_analytics(seeded_target_db.readonly_dsn)
    validated = validate_sql(
        "SELECT count(*) AS n FROM analytics.orders a "
        "CROSS JOIN analytics.orders b CROSS JOIN analytics.orders c",
        snapshot,
        max_rows=10,
    )

    with pytest.raises(ExecutionError) as excinfo:
        execute_readonly(
            seeded_target_db.readonly_dsn,
            validated,
            max_rows=10,
            statement_timeout="100ms",
        )

    error = excinfo.value
    assert error.timed_out is True
    assert error.sqlstate == "57014"
