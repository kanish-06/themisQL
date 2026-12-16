"""Tests for the themis-eval CLI config selection and APP_DATABASE_URL checks."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from themis_core.config import C0_CONFIG, C1_CONFIG, C2_CONFIG, C3_CONFIG, PipelineConfig
from themis_eval import cli
from themis_eval.baseline import BaselineSummary


class _FakeLLMClient:
    def __init__(self, *, cache_dir: Path | None = None) -> None:
        self.cache_dir = cache_dir


def _summary() -> BaselineSummary:
    return BaselineSummary(
        total=0,
        strict_correct=0,
        lenient_correct=0,
        errors=0,
        valid_sql=0,
        strict_accuracy=None,
        lenient_accuracy=None,
        valid_sql_rate=None,
        mean_latency_ms=None,
        latency_p50_ms=None,
        latency_p95_ms=None,
    )


def _install_fakes(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    captured: dict[str, Any] = {}

    monkeypatch.setattr(cli, "load_cases", lambda _path: [])
    monkeypatch.setattr(cli, "OpenAICompatibleLLMClient", _FakeLLMClient)

    def _run_baseline(cases: Any, **kwargs: Any) -> Any:
        captured["cases"] = cases
        captured["kwargs"] = kwargs
        return SimpleNamespace(summary=_summary(), retrieval_recall=None)

    monkeypatch.setattr(cli, "run_baseline", _run_baseline)
    monkeypatch.setattr(cli, "write_baseline_reports", lambda *args, **kwargs: None)
    return captured


@pytest.mark.parametrize(
    ("preset", "expected"),
    [
        ("c0", C0_CONFIG),
        ("c1", C1_CONFIG),
        ("c2", C2_CONFIG),
        ("c3", C3_CONFIG),
    ],
)
def test_cli_selects_requested_config_preset(
    monkeypatch: pytest.MonkeyPatch,
    preset: str,
    expected: PipelineConfig,
) -> None:
    captured = _install_fakes(monkeypatch)
    argv = [
        "baseline",
        "--config",
        preset,
        "--cases",
        "ignored.yaml",
        "--target-database-url",
        "postgresql://reader@localhost/target",
        "--app-database-url",
        "postgresql://app@localhost/app",
        "--markdown",
        "ignored.md",
        "--jsonl",
        "ignored.jsonl",
    ]

    exit_code = cli.main(argv)

    assert exit_code == 0
    assert captured["kwargs"]["config"] is expected
    expected_app_dsn = None if preset == "c0" else "postgresql://app@localhost/app"
    assert captured["kwargs"]["app_database_url"] == expected_app_dsn


def test_cli_c3_requires_app_database_url(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _install_fakes(monkeypatch)
    monkeypatch.delenv("APP_DATABASE_URL", raising=False)

    exit_code = cli.main(
        [
            "baseline",
            "--config",
            "c3",
            "--cases",
            "ignored.yaml",
            "--target-database-url",
            "postgresql://reader@localhost/target",
        ]
    )

    assert exit_code == 2
    assert "APP_DATABASE_URL is required for --config c3" in capsys.readouterr().err


def test_cli_c3_uses_app_database_url_from_environment(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    captured = _install_fakes(monkeypatch)
    monkeypatch.setenv("APP_DATABASE_URL", "postgresql://env-app@localhost/app")

    exit_code = cli.main(
        [
            "baseline",
            "--config",
            "c3",
            "--cases",
            "ignored.yaml",
            "--target-database-url",
            "postgresql://reader@localhost/target",
            "--markdown",
            "ignored.md",
            "--jsonl",
            "ignored.jsonl",
        ]
    )

    assert exit_code == 0
    assert captured["kwargs"]["config"] is C3_CONFIG
    assert captured["kwargs"]["app_database_url"] == "postgresql://env-app@localhost/app"


def test_cli_c0_does_not_require_app_database_url(monkeypatch: pytest.MonkeyPatch) -> None:
    captured = _install_fakes(monkeypatch)
    monkeypatch.delenv("APP_DATABASE_URL", raising=False)

    exit_code = cli.main(
        [
            "baseline",
            "--config",
            "c0",
            "--cases",
            "ignored.yaml",
            "--target-database-url",
            "postgresql://reader@localhost/target",
            "--markdown",
            "ignored.md",
            "--jsonl",
            "ignored.jsonl",
        ]
    )

    assert exit_code == 0
    assert captured["kwargs"]["config"] is C0_CONFIG
    assert captured["kwargs"]["app_database_url"] is None
