"""Schema drift detection (M4).

Compares the live target_db schema fingerprint against the indexed snapshot
stored in app_db. Used at API startup and before query execution.
"""

from __future__ import annotations

from dataclasses import dataclass

import psycopg
from psycopg.rows import dict_row

from themis_core.index.introspect import compute_schema_fingerprint
from themis_core.schema import introspect_analytics


class DriftError(RuntimeError):
    """Raised when schema drift is detected and configured to fail."""


@dataclass(frozen=True, slots=True)
class DriftResult:
    """Result of a drift check."""

    current_fingerprint: str
    indexed_fingerprint: str | None
    is_drifted: bool
    snapshot_id: int | None
    indexed_at: str | None
    message: str


DEFAULT_CONNECT_TIMEOUT_SECONDS = 5


def get_latest_indexed_fingerprint(
    app_dsn: str,
    *,
    connect_timeout: int = DEFAULT_CONNECT_TIMEOUT_SECONDS,
) -> tuple[str | None, int | None, str | None]:
    """Fetch the latest indexed schema fingerprint from app_db.

    Returns: (fingerprint, snapshot_id, indexed_at) or (None, None, None) if no index exists.
    """
    with (
        psycopg.connect(app_dsn, connect_timeout=connect_timeout, autocommit=True) as conn,
        conn.cursor(row_factory=dict_row) as cur,
    ):
        cur.execute(
            """
            SELECT schema_fingerprint, id, indexed_at
            FROM schema_index.snapshots
            ORDER BY indexed_at DESC
            LIMIT 1
            """
        )
        row = cur.fetchone()
        if row is None:
            return None, None, None
        return row["schema_fingerprint"], row["id"], str(row["indexed_at"])


def get_current_schema_fingerprint(
    target_dsn: str,
    *,
    connect_timeout: int = DEFAULT_CONNECT_TIMEOUT_SECONDS,
) -> str:
    """Compute the current schema fingerprint from target_db."""
    snapshot = introspect_analytics(target_dsn, connect_timeout=connect_timeout)
    return compute_schema_fingerprint(snapshot)


def check_schema_drift(
    target_dsn: str,
    app_dsn: str,
    *,
    connect_timeout: int = DEFAULT_CONNECT_TIMEOUT_SECONDS,
    fail_on_drift: bool = False,
) -> DriftResult:
    """Compare live target_db fingerprint with indexed snapshot.

    Args:
        target_dsn: Target database (analytics views) DSN.
        app_dsn: App database (schema_index) DSN.
        connect_timeout: Connection timeout in seconds.
        fail_on_drift: If True, raise DriftError when drift detected.

    Returns:
        DriftResult with comparison details.

    Raises:
        DriftError: If fail_on_drift=True and drift detected.
    """
    current_fp = get_current_schema_fingerprint(target_dsn, connect_timeout=connect_timeout)
    indexed_fp, snapshot_id, indexed_at = get_latest_indexed_fingerprint(
        app_dsn, connect_timeout=connect_timeout
    )

    if indexed_fp is None:
        result = DriftResult(
            current_fingerprint=current_fp,
            indexed_fingerprint=None,
            is_drifted=True,
            snapshot_id=None,
            indexed_at=None,
            message="No schema index found in app_db. Run the indexer to create initial index.",
        )
        if fail_on_drift:
            raise DriftError(result.message)
        return result

    is_drifted = current_fp != indexed_fp
    if is_drifted:
        message = (
            f"Schema drift detected: current fingerprint {current_fp[:16]}... "
            f"differs from indexed {indexed_fp[:16]}... (snapshot {snapshot_id})"
        )
    else:
        message = (
            f"Schema fingerprint matches index (snapshot {snapshot_id}, indexed at {indexed_at})."
        )

    result = DriftResult(
        current_fingerprint=current_fp,
        indexed_fingerprint=indexed_fp,
        is_drifted=is_drifted,
        snapshot_id=snapshot_id,
        indexed_at=indexed_at,
        message=message,
    )

    if fail_on_drift and is_drifted:
        raise DriftError(message)

    return result


def check_drift_at_startup(
    target_dsn: str,
    app_dsn: str,
    *,
    connect_timeout: int = DEFAULT_CONNECT_TIMEOUT_SECONDS,
) -> DriftResult:
    """Drift check at API startup (logs warning, never fails)."""
    return check_schema_drift(
        target_dsn,
        app_dsn,
        connect_timeout=connect_timeout,
        fail_on_drift=False,
    )


def check_drift_pre_execution(
    target_dsn: str,
    app_dsn: str,
    *,
    connect_timeout: int = DEFAULT_CONNECT_TIMEOUT_SECONDS,
    schema_mode: str = "full_ddl",
) -> DriftResult:
    """Drift check before query execution.

    For PRUNED mode, we warn on drift. For FULL_DDL, we can skip or warn.
    """
    if schema_mode != "pruned":
        # In FULL_DDL mode, the fingerprint is computed fresh each request,
        # so drift is less critical. Still check and warn.
        return check_schema_drift(
            target_dsn,
            app_dsn,
            connect_timeout=connect_timeout,
            fail_on_drift=False,
        )

    return check_schema_drift(
        target_dsn,
        app_dsn,
        connect_timeout=connect_timeout,
        fail_on_drift=False,
    )
