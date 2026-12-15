"""Integration tests for the minimal read-only executor against the seeded DB."""

from __future__ import annotations

import pytest
from integration_support import SeededTargetDb
from themis_core.executor import ExecutionError, execute_readonly
from themis_core.role_settings import load_statement_timeout

pytestmark = pytest.mark.integration


def test_executor_reads_curated_views_and_rolls_back(
    seeded_target_db: SeededTargetDb,
) -> None:
    result = execute_readonly(
        seeded_target_db.readonly_dsn,
        "SELECT count(*) AS order_count FROM analytics.orders",
        max_rows=10,
        statement_timeout=load_statement_timeout(),
    )

    assert result.columns == ("order_count",)
    assert result.rows == ((45964,),)
    assert result.truncated is False


def test_executor_detects_truncation(seeded_target_db: SeededTargetDb) -> None:
    result = execute_readonly(
        seeded_target_db.readonly_dsn,
        "SELECT generate_series(1, 3) AS n",
        max_rows=2,
    )

    assert result.rows == ((1,), (2,))
    assert result.row_count == 2
    assert result.truncated is True


def test_executor_applies_set_local_timeout(seeded_target_db: SeededTargetDb) -> None:
    with pytest.raises(ExecutionError) as exc_info:
        execute_readonly(
            seeded_target_db.readonly_dsn,
            "SELECT pg_sleep(10)",
            statement_timeout="100ms",
        )

    assert exc_info.value.timed_out is True
    assert exc_info.value.sqlstate == "57014"


def test_executor_refuses_writes(seeded_target_db: SeededTargetDb) -> None:
    with pytest.raises(ExecutionError) as exc_info:
        execute_readonly(
            seeded_target_db.readonly_dsn,
            "INSERT INTO analytics.products (product_id) VALUES (1)",
            statement_timeout="3s",
        )

    assert exc_info.value.timed_out is False
    assert exc_info.value.sqlstate in {"25006", "42501"}
