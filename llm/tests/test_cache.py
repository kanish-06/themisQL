"""Tests for cache key canonicalization, directory resolution and atomic writes."""

from pathlib import Path
from typing import Any

import pytest
from themis_llm import LLMResponse, ResponseCache, build_cache_key, resolve_cache_dir
from themis_llm.models import SQL_OUTPUT_SCHEMA


def key_kwargs() -> dict[str, Any]:
    return {
        "system_prompt": "system",
        "user_prompt": "user",
        "model": "gemini-test-model",
        "base_url_host": "generativelanguage.googleapis.com",
        "temperature": 0.0,
        "output_schema": SQL_OUTPUT_SCHEMA,
    }


def test_cache_key_is_deterministic_sha256_and_order_independent() -> None:
    first = build_cache_key(**key_kwargs())
    second = build_cache_key(**key_kwargs())
    reordered = dict(reversed(list(SQL_OUTPUT_SCHEMA.items())))
    third = build_cache_key(**{**key_kwargs(), "output_schema": reordered})

    assert first == second == third
    assert len(first) == 64
    assert set(first) <= set("0123456789abcdef")


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("system_prompt", "other system"),
        ("user_prompt", "other user"),
        ("model", "other-model"),
        ("base_url_host", "other.example"),
        ("temperature", 0.1),
        ("output_schema", {"type": "object"}),
    ],
)
def test_cache_key_changes_when_any_canonical_field_changes(field: str, value: object) -> None:
    original = build_cache_key(**key_kwargs())
    changed = build_cache_key(**{**key_kwargs(), field: value})

    assert changed != original


def test_resolve_cache_dir_precedence(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.delenv("THEMIS_LLM_CACHE_DIR", raising=False)

    assert resolve_cache_dir() == tmp_path / "home" / ".cache" / "themisql" / "llm"

    monkeypatch.setenv("THEMIS_LLM_CACHE_DIR", str(tmp_path / "env"))
    assert resolve_cache_dir() == tmp_path / "env"

    injected = tmp_path / "injected"
    assert resolve_cache_dir(injected) == injected


def test_response_cache_round_trip_and_corrupt_miss(tmp_path: Path) -> None:
    cache = ResponseCache(tmp_path)
    response = LLMResponse(
        sql="SELECT 1",
        tables_used=["analytics.orders"],
        assumptions=["only one row"],
    )
    key = "a" * 64

    assert cache.get(key) is None

    cache.put(key, response)
    assert cache.get(key) == response
    assert cache.path_for(key).exists()
    assert not list(tmp_path.glob("*.tmp"))

    cache.path_for(key).write_text("{}", encoding="utf-8")
    assert cache.get(key) is None

    cache.path_for(key).write_text("not json", encoding="utf-8")
    assert cache.get(key) is None


def test_response_cache_write_is_atomic(tmp_path: Path) -> None:
    cache = ResponseCache(tmp_path)
    key = "b" * 64
    first = LLMResponse(sql="SELECT 1", tables_used=[], assumptions=[])
    second = LLMResponse(sql="SELECT 2", tables_used=[], assumptions=[])

    cache.put(key, first)
    cache.put(key, second)

    assert cache.get(key) == second
    files = list(tmp_path.iterdir())
    assert files == [cache.path_for(key)]
