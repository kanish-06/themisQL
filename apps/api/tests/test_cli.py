import json
from typing import Any

import httpx
import pytest
from themis_api import cli
from themis_api.ask import AskError, AskResponse


class _FakeHTTPResponse:
    def __init__(self, payload: Any, status_code: int = 200) -> None:
        self._payload = payload
        self.status_code = status_code

    def json(self) -> Any:
        return self._payload


def test_main_remote_prints_json(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def fake_post(url: str, **kwargs: Any) -> _FakeHTTPResponse:
        assert url == "http://api.test/ask"
        assert kwargs["json"] == {"question": "How many products?"}
        return _FakeHTTPResponse({"status": "answered", "sql": "SELECT 1"})

    monkeypatch.setattr(httpx, "post", fake_post)

    exit_code = cli.main(["--url", "http://api.test/", "How many products?"])

    assert exit_code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["sql"] == "SELECT 1"


def test_main_local_prints_ask_response(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def fake_local(question: str, *, max_rows: int | None = None) -> AskResponse:
        assert question == "q"
        assert max_rows == 10
        return AskResponse(status="answered", question=question, sql="SELECT 1")

    monkeypatch.setattr(cli, "run_local", fake_local)

    exit_code = cli.main(["--local", "--max-rows", "10", "q"])

    assert exit_code == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["status"] == "answered"


def test_main_reports_local_errors(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    def fake_local(question: str, *, max_rows: int | None = None) -> AskResponse:
        raise AskError("no db", http_status=503, code="target_db_not_configured")

    monkeypatch.setattr(cli, "run_local", fake_local)

    exit_code = cli.main(["--local", "q"])

    assert exit_code == 1
    payload = json.loads(capsys.readouterr().out)
    assert payload["status"] == "error"
    assert payload["error_code"] == "target_db_not_configured"


def test_main_requires_a_question() -> None:
    with pytest.raises(SystemExit) as exc_info:
        cli.main([])

    assert exc_info.value.code == 2
