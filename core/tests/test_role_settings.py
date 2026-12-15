from pathlib import Path

import pytest
from themis_core.role_settings import (
    DEFAULT_ROLE_SETTINGS_FILE,
    STATEMENT_TIMEOUT_ENV,
    load_statement_timeout,
    parse_pg_duration,
)


@pytest.mark.parametrize(
    ("value", "seconds"),
    [
        ("3s", 3.0),
        ("500ms", 0.5),
        ("1.5s", 1.5),
        ("2min", 120.0),
        (" 3s ", 3.0),
    ],
)
def test_parse_pg_duration(value: str, seconds: float) -> None:
    assert parse_pg_duration(value) == seconds


@pytest.mark.parametrize("value", ["", "3", "3 seconds", "-1s", "0s", "nan s", "3h"])
def test_parse_pg_duration_rejects_invalid_values(value: str) -> None:
    with pytest.raises(ValueError):
        parse_pg_duration(value)


def test_explicit_value_wins_over_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(STATEMENT_TIMEOUT_ENV, "9s")
    timeout = load_statement_timeout("250ms")
    assert timeout.raw == "250ms"
    assert timeout.seconds == 0.25


def test_environment_wins_over_file(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    settings_file = tmp_path / "role_settings.env"
    settings_file.write_text("ASK_READONLY_STATEMENT_TIMEOUT=7s\n", encoding="utf-8")
    monkeypatch.setenv(STATEMENT_TIMEOUT_ENV, "2s")
    timeout = load_statement_timeout(role_settings_file=settings_file)
    assert timeout.raw == "2s"


def test_reads_named_file(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.delenv(STATEMENT_TIMEOUT_ENV, raising=False)
    settings_file = tmp_path / "role_settings.env"
    settings_file.write_text(
        "# comment\nASK_READONLY_STATEMENT_TIMEOUT='750ms'\n",
        encoding="utf-8",
    )
    timeout = load_statement_timeout(role_settings_file=settings_file)
    assert timeout.raw == "750ms"
    assert timeout.seconds == 0.75


def test_repository_default_file_is_the_single_constant(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv(STATEMENT_TIMEOUT_ENV, raising=False)
    timeout = load_statement_timeout(role_settings_file=DEFAULT_ROLE_SETTINGS_FILE)
    assert timeout.raw == "3s"
    assert timeout.seconds == 3.0


def test_missing_key_raises(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.delenv(STATEMENT_TIMEOUT_ENV, raising=False)
    settings_file = tmp_path / "role_settings.env"
    settings_file.write_text("OTHER=1\n", encoding="utf-8")
    with pytest.raises(ValueError, match="ASK_READONLY_STATEMENT_TIMEOUT"):
        load_statement_timeout(role_settings_file=settings_file)


def test_missing_file_raises(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.delenv(STATEMENT_TIMEOUT_ENV, raising=False)
    with pytest.raises(ValueError, match="cannot read role settings file"):
        load_statement_timeout(role_settings_file=tmp_path / "absent.env")
