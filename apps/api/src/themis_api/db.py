"""Minimal database connectivity checks for readiness reporting."""

from dataclasses import dataclass

import psycopg
from pydantic import SecretStr


@dataclass(frozen=True, slots=True)
class DatabaseCheck:
    """Result of one readiness check; deliberately contains no connection details."""

    name: str
    ok: bool


def check_database(name: str, dsn: SecretStr, connect_timeout_seconds: int) -> DatabaseCheck:
    """Run ``SELECT 1`` against one database with a bounded connection timeout."""
    try:
        with (
            psycopg.connect(
                dsn.get_secret_value(),
                connect_timeout=connect_timeout_seconds,
                autocommit=True,
            ) as connection,
            connection.cursor() as cursor,
        ):
            cursor.execute("SELECT 1")
            cursor.fetchone()
    except psycopg.Error:
        return DatabaseCheck(name=name, ok=False)
    return DatabaseCheck(name=name, ok=True)
