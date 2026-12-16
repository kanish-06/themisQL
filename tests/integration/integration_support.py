"""Shared helpers/constants for the integration suite.

This module is imported by ``conftest.py`` and the integration test modules. It
deliberately reads the statement-timeout value from the same env file that
``infra/target-db/bootstrap.sh`` feeds into the role SQL.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
TARGET_DB_IMAGE = "postgres:16.16-bookworm"
APP_DB_IMAGE = "pgvector/pgvector:0.8.7-pg16-bookworm"
MIGRATIONS_DIR = REPO_ROOT / "infra" / "app-db" / "migrations"
ROLE_SETTINGS_FILE = REPO_ROOT / "infra/target-db" / "role_settings.env"
TARGET_SQL_DIR = REPO_ROOT / "infra/target-db" / "sql"
GRANTS_SQL_FILE = TARGET_SQL_DIR / "30_analytics_grants.sql"
GOLDEN_FILE = REPO_ROOT / "seed" / "golden_aggregates.json"


@dataclass(frozen=True, slots=True)
class RoleSettings:
    """Named role constants shared with the bootstrap SQL."""

    statement_timeout: str


@dataclass(frozen=True, slots=True)
class SeededTargetDb:
    """Connection strings for the seeded testcontainer."""

    admin_dsn: str
    readonly_dsn: str


@dataclass(frozen=True, slots=True)
class AppDb:
    """Connection string for the app-db/testcontainer with audit migrations."""

    dsn: str


def load_role_settings(path: Path = ROLE_SETTINGS_FILE) -> RoleSettings:
    """Parse the tiny KEY=VALUE file used by both Compose and the tests."""
    values: dict[str, str] = {}
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        key, separator, value = line.partition("=")
        if not separator:
            raise ValueError(f"invalid line in {path}: {raw_line!r}")
        values[key.strip()] = value.strip().strip("\"'")
    timeout = values.get("ASK_READONLY_STATEMENT_TIMEOUT")
    if not timeout:
        raise ValueError(f"ASK_READONLY_STATEMENT_TIMEOUT missing from {path}")
    return RoleSettings(statement_timeout=timeout)


ROLE_SETTINGS = load_role_settings()


def parse_pg_duration_seconds(value: str) -> float:
    """Convert a PostgreSQL duration such as ``3s`` or ``500ms`` to seconds."""
    match = re.fullmatch(r"\s*(\d+(?:\.\d+)?)\s*(ms|s|min)\s*", value)
    if match is None:
        raise ValueError(f"unsupported PostgreSQL duration: {value!r}")
    amount = float(match.group(1))
    unit = match.group(2)
    if unit == "ms":
        return amount / 1_000.0
    if unit == "min":
        return amount * 60.0
    return amount
