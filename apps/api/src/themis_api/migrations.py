"""Idempotent app-db migrations applied at API startup and by tests.

The SQL files are the single source of truth. Compose mounts the same file into
the app-db init directory for fresh volumes; startup runs it again safely.
"""

from __future__ import annotations

import os
from pathlib import Path

import psycopg

MIGRATIONS_DIR_ENV = "THEMIS_APP_MIGRATIONS_DIR"
DEFAULT_MIGRATIONS_DIR = Path(__file__).resolve().parents[4] / "infra" / "app-db" / "migrations"


class MigrationError(RuntimeError):
    """Raised when the app-db migration directory cannot be applied."""


def resolve_migrations_dir(explicit: Path | str | None = None) -> Path:
    """Resolve the migrations directory from an argument, env or repo default."""

    if explicit is not None:
        path = Path(explicit)
    else:
        configured = os.environ.get(MIGRATIONS_DIR_ENV)
        path = Path(configured) if configured else DEFAULT_MIGRATIONS_DIR
    if not path.is_dir():
        raise MigrationError(f"app-db migrations directory not found: {path}")
    return path


def migration_files(migrations_dir: Path | str | None = None) -> tuple[Path, ...]:
    """Return the ordered ``*.sql`` migration files."""

    directory = resolve_migrations_dir(migrations_dir)
    files = tuple(sorted(directory.glob("*.sql")))
    if not files:
        raise MigrationError(f"no app-db migrations found in {directory}")
    return files


def apply_migrations(
    dsn: str,
    *,
    migrations_dir: Path | str | None = None,
) -> tuple[str, ...]:
    """Apply every migration file in lexical order and return their names."""

    if not dsn.strip():
        raise ValueError("dsn must not be empty")

    files = migration_files(migrations_dir)
    applied: list[str] = []
    with psycopg.connect(dsn, autocommit=True) as connection:
        for path in files:
            statement = path.read_text(encoding="utf-8")
            try:
                with connection.cursor() as cursor:
                    cursor.execute(statement)
            except psycopg.Error as exc:
                raise MigrationError(f"failed to apply {path.name}: {exc}") from exc
            applied.append(path.name)
    return tuple(applied)
