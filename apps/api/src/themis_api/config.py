"""Environment-driven API settings."""

import os
from functools import lru_cache

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

DEFAULT_CORS_ORIGINS = ("http://localhost:3000", "http://127.0.0.1:3000")


def cors_origins_from_env() -> list[str]:
    """Read comma-separated browser origins without forcing full settings validation."""

    raw = os.environ.get("CORS_ORIGINS", "")
    if not raw.strip():
        return list(DEFAULT_CORS_ORIGINS)
    return [origin.strip() for origin in raw.split(",") if origin.strip()]


class Settings(BaseSettings):
    """Runtime configuration for the API.

    The URLs embed role passwords, so they are kept as ``SecretStr`` and never logged.
    """

    model_config = SettingsConfigDict(extra="ignore")

    target_database_url: SecretStr = Field(validation_alias="TARGET_DATABASE_URL")
    app_database_url: SecretStr = Field(validation_alias="APP_DATABASE_URL")
    cors_origins: str = Field(
        default=",".join(DEFAULT_CORS_ORIGINS),
        validation_alias="CORS_ORIGINS",
    )
    db_connect_timeout_seconds: int = Field(default=2, ge=1, le=30)
    ask_max_rows: int = Field(default=200, ge=1, le=10_000, validation_alias="ASK_MAX_ROWS")

    # M3: repair loop settings
    ask_repair_enabled: bool = Field(default=True, validation_alias="ASK_REPAIR_ENABLED")
    ask_repair_wall_clock_seconds: float = Field(
        default=60.0, gt=0, le=600, validation_alias="ASK_REPAIR_WALL_CLOCK_SECONDS"
    )


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return cached settings, read lazily so the liveness probe needs no database config."""
    # pydantic-settings populates required fields from the environment at runtime.
    return Settings()  # type: ignore[call-arg]
