"""Single source of truth for the read-only executor statement timeout.

The authoritative value lives in ``infra/target-db/role_settings.env`` as
``ASK_READONLY_STATEMENT_TIMEOUT``. The target-database bootstrap SQL and Compose
inject the same variable; the application loader below reads the environment
first (Compose/container path) and falls back to the file (local development).
"""

from __future__ import annotations

import math
import os
import re
from dataclasses import dataclass
from pathlib import Path

STATEMENT_TIMEOUT_KEY = "ASK_READONLY_STATEMENT_TIMEOUT"
STATEMENT_TIMEOUT_ENV = STATEMENT_TIMEOUT_KEY
ROLE_SETTINGS_FILE_ENV = "THEMIS_ROLE_SETTINGS_FILE"

# ``core/src/themis_core/role_settings.py`` -> repository root.
REPO_ROOT = Path(__file__).resolve().parents[3]
DEFAULT_ROLE_SETTINGS_FILE = REPO_ROOT / "infra" / "target-db" / "role_settings.env"

_DURATION_PATTERN = re.compile(r"^(?P<amount>\d+(?:\.\d+)?)(?P<unit>ms|s|min)$")
_UNIT_SECONDS = {"ms": 0.001, "s": 1.0, "min": 60.0}


@dataclass(frozen=True, slots=True)
class StatementTimeout:
    """Validated PostgreSQL duration and its equivalent in seconds."""

    raw: str
    seconds: float


def parse_pg_duration(value: str) -> float:
    """Convert a PostgreSQL duration such as ``3s`` or ``500ms`` to seconds.

    Only the units used by ``role_settings.env`` are accepted. The value must be
    strictly positive because the executor relies on it as a backstop.
    """

    match = _DURATION_PATTERN.fullmatch(value.strip())
    if match is None:
        raise ValueError(
            f"unsupported PostgreSQL duration {value!r}; expected a positive value "
            "with unit ms, s or min"
        )
    seconds = float(match.group("amount")) * _UNIT_SECONDS[match.group("unit")]
    if not math.isfinite(seconds) or seconds <= 0:
        raise ValueError(f"statement timeout must be positive and finite, got {value!r}")
    return seconds


def load_statement_timeout(
    value: str | None = None,
    *,
    role_settings_file: Path | None = None,
) -> StatementTimeout:
    """Resolve and validate the named statement-timeout constant.

    Precedence: explicit ``value``, then ``ASK_READONLY_STATEMENT_TIMEOUT`` in the
    environment, then the file named by ``THEMIS_ROLE_SETTINGS_FILE``, then the
    repository copy of ``infra/target-db/role_settings.env``.
    """

    raw = value
    if raw is None:
        raw = os.environ.get(STATEMENT_TIMEOUT_ENV)
    if raw is None:
        path = role_settings_file
        if path is None:
            env_path = os.environ.get(ROLE_SETTINGS_FILE_ENV)
            path = Path(env_path).expanduser() if env_path else DEFAULT_ROLE_SETTINGS_FILE
        raw = _read_settings_file(path).get(STATEMENT_TIMEOUT_KEY)
        if raw is None:
            raise ValueError(f"{STATEMENT_TIMEOUT_KEY} missing from {path}")

    raw = raw.strip()
    return StatementTimeout(raw=raw, seconds=parse_pg_duration(raw))


def _read_settings_file(path: Path) -> dict[str, str]:
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise ValueError(
            f"cannot read role settings file {path}: {exc}. Set "
            f"{STATEMENT_TIMEOUT_ENV} or {ROLE_SETTINGS_FILE_ENV}."
        ) from exc

    values: dict[str, str] = {}
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        key, separator, value = line.partition("=")
        if not separator:
            raise ValueError(f"invalid line in {path}: {raw_line!r}")
        values[key.strip()] = value.strip().strip("\"'")
    return values
