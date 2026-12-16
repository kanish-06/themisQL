"""Session-scoped PostgreSQL 16 testcontainer with bootstrap + small seed."""

from __future__ import annotations

import time
from collections.abc import Iterator

import psycopg
import pytest
from integration_support import (
    APP_DB_IMAGE,
    GRANTS_SQL_FILE,
    MIGRATIONS_DIR,
    REPO_ROOT,
    ROLE_SETTINGS,
    ROLE_SETTINGS_FILE,
    TARGET_DB_IMAGE,
    TARGET_SQL_DIR,
    AppDb,
    SeededTargetDb,
)
from testcontainers.core.container import DockerContainer
from themis_api.migrations import apply_migrations
from themis_seed.generator import generate_seed_data
from themis_seed.loader import apply_seed
from themis_seed.presets import SMALL


def _wait_for_connection(dsn: str, timeout_seconds: float = 90.0) -> None:
    """Poll over TCP until the final PostgreSQL server accepts host connections."""
    deadline = time.monotonic() + timeout_seconds
    last_error: Exception | None = None
    while time.monotonic() < deadline:
        try:
            with psycopg.connect(dsn, connect_timeout=2):
                return
        except psycopg.OperationalError as exc:
            last_error = exc
            time.sleep(1.0)
    raise RuntimeError(
        f"PostgreSQL did not accept connections within {timeout_seconds:.0f}s"
    ) from last_error


@pytest.fixture(scope="session")
def seeded_target_db() -> Iterator[SeededTargetDb]:
    """Boot Postgres 16, run bootstrap.sh, seed once, and yield DSNs."""
    admin_password = "themis_test_admin"
    readonly_password = "themis_test_readonly"

    container = DockerContainer(TARGET_DB_IMAGE)
    container.with_env("POSTGRES_USER", "themis_admin")
    container.with_env("POSTGRES_PASSWORD", admin_password)
    container.with_env("POSTGRES_DB", "themis_target")
    container.with_env("ASK_READONLY_PASSWORD", readonly_password)
    container.with_env("ASK_READONLY_STATEMENT_TIMEOUT", ROLE_SETTINGS.statement_timeout)
    container.with_env("THEMIS_SQL_DIR", "/opt/themis/target-db/sql")
    container.with_env("THEMIS_ROLE_SETTINGS_FILE", "/opt/themis/target-db/role_settings.env")
    container.with_exposed_ports(5432)
    container.with_volume_mapping(str(TARGET_SQL_DIR), "/opt/themis/target-db/sql", mode="ro")
    container.with_volume_mapping(
        str(ROLE_SETTINGS_FILE),
        "/opt/themis/target-db/role_settings.env",
        mode="ro",
    )
    container.with_volume_mapping(
        str(REPO_ROOT / "infra" / "target-db" / "bootstrap.sh"),
        "/opt/themis/target-db/bootstrap.sh",
        mode="ro",
    )

    container.start()
    try:
        host = container.get_container_host_ip()
        port = container.get_exposed_port(5432)
        admin_dsn = f"postgresql://themis_admin:{admin_password}@{host}:{port}/themis_target"
        readonly_dsn = f"postgresql://ask_readonly:{readonly_password}@{host}:{port}/themis_target"
        _wait_for_connection(admin_dsn)

        result = container.exec(["bash", "/opt/themis/target-db/bootstrap.sh"])
        if result.exit_code != 0:
            output = result.output.decode("utf-8", errors="replace")
            raise RuntimeError(f"target-db bootstrap.sh failed:\n{output}")

        data = generate_seed_data(SMALL)
        apply_seed(admin_dsn, data, GRANTS_SQL_FILE)

        yield SeededTargetDb(admin_dsn=admin_dsn, readonly_dsn=readonly_dsn)
    finally:
        container.stop()


@pytest.fixture(scope="session")
def app_db() -> Iterator[AppDb]:
    """Boot the pgvector app-db image and apply the M3 audit migrations."""

    password = "themis_test_app"

    container = DockerContainer(APP_DB_IMAGE)
    container.with_env("POSTGRES_USER", "themis_app")
    container.with_env("POSTGRES_PASSWORD", password)
    container.with_env("POSTGRES_DB", "themis_app")
    container.with_exposed_ports(5432)

    container.start()
    try:
        host = container.get_container_host_ip()
        port = container.get_exposed_port(5432)
        dsn = f"postgresql://themis_app:{password}@{host}:{port}/themis_app"
        _wait_for_connection(dsn)
        apply_migrations(dsn, migrations_dir=MIGRATIONS_DIR)
        yield AppDb(dsn=dsn)
    finally:
        container.stop()
