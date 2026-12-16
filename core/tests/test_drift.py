"""Tests for schema drift detection (M4)."""

from __future__ import annotations

from collections.abc import Generator
from typing import Any
from unittest.mock import MagicMock, patch

import pytest
from themis_core.index.drift import (
    DriftError,
    DriftResult,
    check_drift_at_startup,
    check_drift_pre_execution,
    check_schema_drift,
    get_current_schema_fingerprint,
    get_latest_indexed_fingerprint,
)
from themis_core.schema import SchemaColumn, SchemaSnapshot, SchemaView


@pytest.fixture
def mock_db_connections() -> Generator[tuple[MagicMock, MagicMock], None, None]:
    """Mock both target_db and app_db connections."""
    target_mock = MagicMock()
    app_mock = MagicMock()

    # Connection __enter__ returns self
    target_mock.__enter__ = MagicMock(return_value=target_mock)
    target_mock.__exit__ = MagicMock(return_value=None)
    app_mock.__enter__ = MagicMock(return_value=app_mock)
    app_mock.__exit__ = MagicMock(return_value=None)

    # Create cursor mocks
    target_cursor = MagicMock()
    target_cursor.__enter__ = MagicMock(return_value=target_cursor)
    target_cursor.__exit__ = MagicMock(return_value=None)

    app_cursor = MagicMock()
    app_cursor.__enter__ = MagicMock(return_value=app_cursor)
    app_cursor.__exit__ = MagicMock(return_value=None)

    # Configure .cursor() to return the cursor mock
    target_mock.cursor = MagicMock(return_value=target_cursor)
    app_mock.cursor = MagicMock(return_value=app_cursor)

    with patch("themis_core.index.drift.psycopg.connect") as mock_connect:

        def connect_side_effect(dsn: str, **kwargs: Any) -> MagicMock:
            if "target" in dsn or "5433" in dsn:
                return target_mock
            return app_mock

        mock_connect.side_effect = connect_side_effect
        yield target_mock, app_mock


class TestGetLatestIndexedFingerprint:
    """Tests for fetching the latest indexed fingerprint."""

    def test_no_snapshots_returns_none(
        self, mock_db_connections: tuple[MagicMock, MagicMock]
    ) -> None:
        """Should return (None, None, None) when no snapshots exist."""
        _, app_mock = mock_db_connections
        app_cursor = app_mock.cursor().__enter__()
        app_cursor.fetchone.return_value = None

        fp, sid, indexed_at = get_latest_indexed_fingerprint("postgresql://app/db")
        assert fp is None
        assert sid is None
        assert indexed_at is None

    def test_returns_fingerprint_when_exists(
        self, mock_db_connections: tuple[MagicMock, MagicMock]
    ) -> None:
        """Should return fingerprint, snapshot_id, and indexed_at when snapshot exists."""
        _, app_mock = mock_db_connections
        app_cursor = app_mock.cursor().__enter__()
        app_cursor.fetchone.return_value = {
            "schema_fingerprint": "abc123",
            "id": 42,
            "indexed_at": "2024-01-01 12:00:00",
        }

        fp, sid, indexed_at = get_latest_indexed_fingerprint("postgresql://app/db")
        assert fp == "abc123"
        assert sid == 42
        assert indexed_at == "2024-01-01 12:00:00"


class TestGetCurrentSchemaFingerprint:
    """Tests for computing current schema fingerprint."""

    def test_computes_fingerprint_from_snapshot(
        self, mock_db_connections: tuple[MagicMock, MagicMock]
    ) -> None:
        """Should compute fingerprint from introspected snapshot."""
        _target_mock, _ = mock_db_connections

        with patch("themis_core.index.drift.introspect_analytics") as mock_introspect:
            mock_introspect.return_value = SchemaSnapshot(
                views=(
                    SchemaView(
                        name="orders",
                        comment="Curated orders",
                        columns=(
                            SchemaColumn("order_id", "bigint", True, None),
                            SchemaColumn("customer_id", "integer", True, None),
                        ),
                    ),
                )
            )
            fp = get_current_schema_fingerprint("postgresql://target/db")
            assert isinstance(fp, str)
            assert len(fp) == 64  # SHA-256 hex digest


class TestCheckSchemaDrift:
    """Tests for schema drift detection."""

    def test_no_index_returns_drifted(
        self, mock_db_connections: tuple[MagicMock, MagicMock]
    ) -> None:
        """Should return drifted=True when no index exists."""
        _, app_mock = mock_db_connections
        app_cursor = app_mock.cursor().__enter__()
        app_cursor.fetchone.return_value = None

        with patch(
            "themis_core.index.drift.get_current_schema_fingerprint", return_value="current_fp"
        ):
            result = check_schema_drift("postgresql://target/db", "postgresql://app/db")

        assert result.is_drifted is True
        assert result.current_fingerprint == "current_fp"
        assert result.indexed_fingerprint is None
        assert "No schema index found" in result.message

    def test_matching_fingerprints_not_drifted(
        self, mock_db_connections: tuple[MagicMock, MagicMock]
    ) -> None:
        """Should return drifted=False when fingerprints match."""
        _, app_mock = mock_db_connections
        app_cursor = app_mock.cursor().__enter__()
        app_cursor.fetchone.return_value = {
            "schema_fingerprint": "same_fp",
            "id": 1,
            "indexed_at": "2024-01-01 12:00:00",
        }

        with patch(
            "themis_core.index.drift.get_current_schema_fingerprint", return_value="same_fp"
        ):
            result = check_schema_drift("postgresql://target/db", "postgresql://app/db")

        assert result.is_drifted is False
        assert result.current_fingerprint == "same_fp"
        assert result.indexed_fingerprint == "same_fp"
        assert "matches index" in result.message

    def test_different_fingerprints_drifted(
        self, mock_db_connections: tuple[MagicMock, MagicMock]
    ) -> None:
        """Should return drifted=True when fingerprints differ."""
        _, app_mock = mock_db_connections
        app_cursor = app_mock.cursor().__enter__()
        app_cursor.fetchone.return_value = {
            "schema_fingerprint": "old_fp",
            "id": 1,
            "indexed_at": "2024-01-01 12:00:00",
        }

        with patch("themis_core.index.drift.get_current_schema_fingerprint", return_value="new_fp"):
            result = check_schema_drift("postgresql://target/db", "postgresql://app/db")

        assert result.is_drifted is True
        assert result.current_fingerprint == "new_fp"
        assert result.indexed_fingerprint == "old_fp"
        assert "differs from indexed" in result.message

    def test_fail_on_drift_raises_when_drifted(
        self, mock_db_connections: tuple[MagicMock, MagicMock]
    ) -> None:
        """Should raise DriftError when fail_on_drift=True and drift detected."""
        _, app_mock = mock_db_connections
        app_cursor = app_mock.cursor().__enter__()
        app_cursor.fetchone.return_value = {
            "schema_fingerprint": "old_fp",
            "id": 1,
            "indexed_at": "2024-01-01 12:00:00",
        }

        with (
            patch("themis_core.index.drift.get_current_schema_fingerprint", return_value="new_fp"),
            pytest.raises(DriftError, match="differs from indexed"),
        ):
            check_schema_drift(
                "postgresql://target/db",
                "postgresql://app/db",
                fail_on_drift=True,
            )

    def test_fail_on_drift_does_not_raise_when_no_drift(
        self, mock_db_connections: tuple[MagicMock, MagicMock]
    ) -> None:
        """Should not raise when fail_on_drift=True but no drift."""
        _, app_mock = mock_db_connections
        app_cursor = app_mock.cursor().__enter__()
        app_cursor.fetchone.return_value = {
            "schema_fingerprint": "same_fp",
            "id": 1,
            "indexed_at": "2024-01-01 12:00:00",
        }

        with patch(
            "themis_core.index.drift.get_current_schema_fingerprint", return_value="same_fp"
        ):
            result = check_schema_drift(
                "postgresql://target/db",
                "postgresql://app/db",
                fail_on_drift=True,
            )
        assert result.is_drifted is False


class TestCheckDriftAtStartup:
    """Tests for startup drift check (warn only)."""

    def test_returns_result_without_raising(
        self, mock_db_connections: tuple[MagicMock, MagicMock]
    ) -> None:
        """Should return DriftResult even when drifted, without raising."""
        _, app_mock = mock_db_connections
        app_cursor = app_mock.cursor().__enter__()
        app_cursor.fetchone.return_value = {
            "schema_fingerprint": "old_fp",
            "id": 1,
            "indexed_at": "2024-01-01 12:00:00",
        }

        with patch("themis_core.index.drift.get_current_schema_fingerprint", return_value="new_fp"):
            result = check_drift_at_startup("postgresql://target/db", "postgresql://app/db")

        assert result.is_drifted is True
        assert isinstance(result, DriftResult)


class TestCheckDriftPreExecution:
    """Tests for pre-execution drift check."""

    def test_skips_for_full_ddl_mode(
        self, mock_db_connections: tuple[MagicMock, MagicMock]
    ) -> None:
        """Should still check drift even for full_ddl but with schema_mode passed."""
        _, app_mock = mock_db_connections
        app_cursor = app_mock.cursor().__enter__()
        app_cursor.fetchone.return_value = {
            "schema_fingerprint": "same_fp",
            "id": 1,
            "indexed_at": "2024-01-01 12:00:00",
        }

        with patch(
            "themis_core.index.drift.get_current_schema_fingerprint", return_value="same_fp"
        ):
            result = check_drift_pre_execution(
                "postgresql://target/db",
                "postgresql://app/db",
                schema_mode="full_ddl",
            )

        assert result.is_drifted is False

    def test_checks_for_pruned_mode(self, mock_db_connections: tuple[MagicMock, MagicMock]) -> None:
        """Should check drift for pruned mode."""
        _, app_mock = mock_db_connections
        app_cursor = app_mock.cursor().__enter__()
        app_cursor.fetchone.return_value = {
            "schema_fingerprint": "old_fp",
            "id": 1,
            "indexed_at": "2024-01-01 12:00:00",
        }

        with patch("themis_core.index.drift.get_current_schema_fingerprint", return_value="new_fp"):
            result = check_drift_pre_execution(
                "postgresql://target/db",
                "postgresql://app/db",
                schema_mode="pruned",
            )

        assert result.is_drifted is True
