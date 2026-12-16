"""The ask_readonly statement timeout comes from the shared named constant."""

from __future__ import annotations

import time

import psycopg
import pytest
from integration_support import (
    ROLE_SETTINGS,
    SeededTargetDb,
    parse_pg_duration_seconds,
)

pytestmark = pytest.mark.integration


def test_long_running_query_hits_statement_timeout(
    seeded_target_db: SeededTargetDb,
) -> None:
    expected_seconds = parse_pg_duration_seconds(ROLE_SETTINGS.statement_timeout)

    with psycopg.connect(seeded_target_db.readonly_dsn, autocommit=True) as readonly:
        shown = readonly.execute("SHOW statement_timeout").fetchone()
        assert shown == (ROLE_SETTINGS.statement_timeout,)

        started = time.monotonic()
        with pytest.raises(psycopg.errors.QueryCanceled) as excinfo:
            readonly.execute("SELECT pg_sleep(%s)", (expected_seconds + 2.0,))
        elapsed = time.monotonic() - started

    assert excinfo.value.sqlstate == "57014"
    assert "statement timeout" in str(excinfo.value).lower()
    assert expected_seconds * 0.8 <= elapsed < expected_seconds + 5.0
