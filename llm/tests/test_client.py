"""Tests for the LLM interface and OpenAI-compatible client using a stub HTTP client."""

import json
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import pytest
from themis_llm import (
    API_KEY_ENV,
    BASE_URL_ENV,
    MIN_INTERVAL_ENV,
    MODEL_ENV,
    LLMClient,
    LLMConfigurationError,
    LLMHTTPError,
    LLMInvalidOutputError,
    LLMRequest,
    LLMResponse,
    LLMResponseError,
    OpenAICompatibleLLMClient,
)
from themis_llm.models import SQL_OUTPUT_SCHEMA

TEST_BASE_URL = "https://generativelanguage.googleapis.com/v1beta/openai/"
TEST_API_KEY = "test-key-not-real"
TEST_MODEL = "gemini-test-model"


class StubResponse:
    def __init__(
        self,
        status_code: int = 200,
        *,
        json_body: Any = None,
        headers: Mapping[str, str] | None = None,
        json_error: bool = False,
    ) -> None:
        self.status_code = status_code
        self._json_body = json_body
        self.headers = dict(headers or {})
        self._json_error = json_error

    def json(self) -> Any:
        if self._json_error:
            raise ValueError("response body is not JSON")
        return self._json_body


class StubHTTPClient:
    def __init__(self, responses: list[StubResponse] | None = None) -> None:
        self.responses = list(responses or [])
        self.calls: list[dict[str, Any]] = []

    def post(
        self,
        url: str,
        *,
        headers: Mapping[str, str],
        json: Any,
        timeout: float,
    ) -> StubResponse:
        self.calls.append(
            {
                "url": url,
                "headers": dict(headers),
                "payload": json,
                "timeout": timeout,
            }
        )
        if not self.responses:
            raise AssertionError("unexpected HTTP call")
        return self.responses.pop(0)


class FakeClock:
    def __init__(self) -> None:
        self.now = 0.0
        self.sleeps: list[float] = []

    def monotonic(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += seconds


def completion(
    content: str,
    *,
    status_code: int = 200,
    headers: Mapping[str, str] | None = None,
) -> StubResponse:
    return StubResponse(
        status_code,
        json_body={"choices": [{"message": {"role": "assistant", "content": content}}]},
        headers=headers,
    )


def valid_payload() -> dict[str, object]:
    return {
        "sql": "SELECT count(*) FROM analytics.orders",
        "tables_used": ["analytics.orders"],
        "assumptions": [],
    }


def valid_content() -> str:
    return json.dumps(valid_payload())


@pytest.fixture
def llm_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(BASE_URL_ENV, TEST_BASE_URL)
    monkeypatch.setenv(API_KEY_ENV, TEST_API_KEY)
    monkeypatch.setenv(MODEL_ENV, TEST_MODEL)
    monkeypatch.delenv(MIN_INTERVAL_ENV, raising=False)
    monkeypatch.delenv("THEMIS_LLM_CACHE_DIR", raising=False)


class FakeLLMClient:
    def __init__(self, response: LLMResponse) -> None:
        self.response = response
        self.requests: list[LLMRequest] = []

    def generate(self, request: LLMRequest) -> LLMResponse:
        self.requests.append(request)
        return self.response


def test_fake_client_satisfies_llm_client_protocol() -> None:
    response = LLMResponse(sql="SELECT 1", tables_used=[], assumptions=["because"])
    fake = FakeLLMClient(response)
    client: LLMClient = fake

    result = client.generate(LLMRequest(system_prompt="sys", user_prompt="question"))

    assert isinstance(client, LLMClient)
    assert result == response
    assert fake.requests == [LLMRequest(system_prompt="sys", user_prompt="question")]


@pytest.mark.parametrize("missing", [BASE_URL_ENV, API_KEY_ENV, MODEL_ENV])
def test_required_env_missing_is_rejected(
    llm_env: None,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    missing: str,
) -> None:
    monkeypatch.delenv(missing)

    with pytest.raises(LLMConfigurationError, match=missing):
        OpenAICompatibleLLMClient(http_client=StubHTTPClient(), cache_dir=tmp_path)


@pytest.mark.parametrize("bad_url", ["not-a-url", "ftp://example.com/v1", "https:///v1"])
def test_invalid_base_url_is_rejected(
    llm_env: None,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    bad_url: str,
) -> None:
    monkeypatch.setenv(BASE_URL_ENV, bad_url)

    with pytest.raises(LLMConfigurationError, match=BASE_URL_ENV):
        OpenAICompatibleLLMClient(http_client=StubHTTPClient(), cache_dir=tmp_path)


@pytest.mark.parametrize("raw", ["-1", "nan", "not-a-number"])
def test_invalid_min_interval_env_is_rejected(
    llm_env: None,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    raw: str,
) -> None:
    monkeypatch.setenv(MIN_INTERVAL_ENV, raw)

    with pytest.raises(LLMConfigurationError, match=MIN_INTERVAL_ENV):
        OpenAICompatibleLLMClient(http_client=StubHTTPClient(), cache_dir=tmp_path)


def test_request_shape_and_structured_output_parse(llm_env: None, tmp_path: Path) -> None:
    stub = StubHTTPClient([completion(valid_content())])
    client = OpenAICompatibleLLMClient(http_client=stub, cache_dir=tmp_path)

    response = client.generate(
        LLMRequest(system_prompt="You generate SQL.", user_prompt="Count orders.")
    )

    assert client.model == TEST_MODEL
    assert client.base_url_host == "generativelanguage.googleapis.com"
    assert client.min_interval_seconds == 0.0
    assert response == LLMResponse(
        sql="SELECT count(*) FROM analytics.orders",
        tables_used=["analytics.orders"],
        assumptions=[],
    )
    assert len(stub.calls) == 1
    call = stub.calls[0]
    assert call["url"] == f"{TEST_BASE_URL.rstrip('/')}/chat/completions"
    assert call["headers"] == {
        "Authorization": f"Bearer {TEST_API_KEY}",
        "Content-Type": "application/json",
    }
    assert call["timeout"] == 60.0
    assert call["payload"] == {
        "model": TEST_MODEL,
        "messages": [
            {"role": "system", "content": "You generate SQL."},
            {"role": "user", "content": "Count orders."},
        ],
        "temperature": 0,
        "max_tokens": 2048,
        "response_format": {
            "type": "json_schema",
            "json_schema": {
                "name": "sql_generation",
                "strict": True,
                "schema": SQL_OUTPUT_SCHEMA,
            },
        },
    }


def test_generate_accepts_null_sql(llm_env: None, tmp_path: Path) -> None:
    payload = {
        "sql": None,
        "tables_used": [],
        "assumptions": ["Question is ambiguous."],
    }
    stub = StubHTTPClient([completion(json.dumps(payload))])
    client = OpenAICompatibleLLMClient(http_client=stub, cache_dir=tmp_path)

    response = client.generate(LLMRequest(system_prompt="s", user_prompt="u"))

    assert response.sql is None
    assert response.assumptions == ["Question is ambiguous."]


def test_nonzero_temperature_is_rejected_without_network_call(
    llm_env: None, tmp_path: Path
) -> None:
    stub = StubHTTPClient([completion(valid_content())])
    client = OpenAICompatibleLLMClient(http_client=stub, cache_dir=tmp_path)

    with pytest.raises(LLMConfigurationError, match="temperature"):
        client.generate(LLMRequest(system_prompt="s", user_prompt="u", temperature=0.7))
    assert stub.calls == []


@pytest.mark.parametrize(
    "invalid_content",
    [
        "not json",
        json.dumps({"sql": "SELECT 1"}),
        json.dumps(
            {
                "sql": "SELECT 1",
                "tables_used": [],
                "assumptions": [],
                "unexpected": True,
            }
        ),
        json.dumps({"sql": 123, "tables_used": [], "assumptions": []}),
    ],
)
def test_invalid_output_gets_one_reformat_retry_and_caches_success(
    llm_env: None, tmp_path: Path, invalid_content: str
) -> None:
    stub = StubHTTPClient([completion(invalid_content), completion(valid_content())])
    client = OpenAICompatibleLLMClient(http_client=stub, cache_dir=tmp_path)
    request = LLMRequest(system_prompt="s", user_prompt="u")

    response = client.generate(request)

    assert response.sql == "SELECT count(*) FROM analytics.orders"
    assert len(stub.calls) == 2
    first_messages = stub.calls[0]["payload"]["messages"]
    second_messages = stub.calls[1]["payload"]["messages"]
    assert first_messages == [
        {"role": "system", "content": "s"},
        {"role": "user", "content": "u"},
    ]
    assert second_messages[:2] == first_messages
    assert second_messages[2] == {"role": "assistant", "content": invalid_content}
    assert second_messages[3]["role"] == "user"
    assert "valid JSON" in second_messages[3]["content"]
    assert stub.calls[1]["payload"]["temperature"] == 0
    assert stub.calls[1]["payload"]["response_format"]["json_schema"]["schema"] == SQL_OUTPUT_SCHEMA

    assert client.generate(request) == response
    assert len(stub.calls) == 2


def test_second_invalid_output_raises_typed_error_without_caching(
    llm_env: None, tmp_path: Path
) -> None:
    stub = StubHTTPClient([completion("still not json"), completion(json.dumps({"sql": 1}))])
    client = OpenAICompatibleLLMClient(http_client=stub, cache_dir=tmp_path)

    with pytest.raises(LLMResponseError, match="reformat") as exc_info:
        client.generate(LLMRequest(system_prompt="s", user_prompt="u"))

    assert isinstance(exc_info.value, LLMInvalidOutputError)
    assert len(stub.calls) == 2
    assert list(tmp_path.iterdir()) == []


def test_malformed_completion_envelope_triggers_reformat_retry(
    llm_env: None, tmp_path: Path
) -> None:
    stub = StubHTTPClient(
        [StubResponse(200, json_body={"choices": []}), completion(valid_content())]
    )
    client = OpenAICompatibleLLMClient(http_client=stub, cache_dir=tmp_path)

    response = client.generate(LLMRequest(system_prompt="s", user_prompt="u"))

    assert response.sql == "SELECT count(*) FROM analytics.orders"
    assert len(stub.calls) == 2
    assert stub.calls[1]["payload"]["messages"][2] == {
        "role": "assistant",
        "content": "",
    }


def test_non_json_success_body_triggers_reformat_retry(llm_env: None, tmp_path: Path) -> None:
    stub = StubHTTPClient([StubResponse(200, json_error=True), completion(valid_content())])
    client = OpenAICompatibleLLMClient(http_client=stub, cache_dir=tmp_path)

    response = client.generate(LLMRequest(system_prompt="s", user_prompt="u"))

    assert response.sql == "SELECT count(*) FROM analytics.orders"
    assert len(stub.calls) == 2


def test_429_retry_honors_retry_after_header(llm_env: None, tmp_path: Path) -> None:
    clock = FakeClock()
    stub = StubHTTPClient(
        [
            StubResponse(429, headers={"Retry-After": "7"}),
            completion(valid_content()),
        ]
    )
    client = OpenAICompatibleLLMClient(
        http_client=stub,
        cache_dir=tmp_path,
        base_backoff_seconds=1.0,
        sleep=clock.sleep,
        monotonic=clock.monotonic,
    )

    response = client.generate(LLMRequest(system_prompt="s", user_prompt="u"))

    assert response.sql == "SELECT count(*) FROM analytics.orders"
    assert len(stub.calls) == 2
    assert clock.sleeps == [7.0]


def test_429_with_invalid_retry_after_uses_exponential_backoff(
    llm_env: None, tmp_path: Path
) -> None:
    clock = FakeClock()
    stub = StubHTTPClient(
        [
            StubResponse(429, headers={"Retry-After": "later"}),
            completion(valid_content()),
        ]
    )
    client = OpenAICompatibleLLMClient(
        http_client=stub,
        cache_dir=tmp_path,
        base_backoff_seconds=0.25,
        sleep=clock.sleep,
        monotonic=clock.monotonic,
    )

    client.generate(LLMRequest(system_prompt="s", user_prompt="u"))

    assert len(stub.calls) == 2
    assert clock.sleeps == [0.25]


def test_5xx_retries_with_exponential_backoff(llm_env: None, tmp_path: Path) -> None:
    clock = FakeClock()
    stub = StubHTTPClient(
        [
            StubResponse(500),
            StubResponse(503),
            completion(valid_content()),
        ]
    )
    client = OpenAICompatibleLLMClient(
        http_client=stub,
        cache_dir=tmp_path,
        max_attempts=3,
        base_backoff_seconds=0.5,
        sleep=clock.sleep,
        monotonic=clock.monotonic,
    )

    response = client.generate(LLMRequest(system_prompt="s", user_prompt="u"))

    assert response.sql == "SELECT count(*) FROM analytics.orders"
    assert len(stub.calls) == 3
    assert clock.sleeps == [0.5, 1.0]


def test_retry_exhaustion_raises_typed_http_error(llm_env: None, tmp_path: Path) -> None:
    clock = FakeClock()
    stub = StubHTTPClient([StubResponse(500), StubResponse(502), StubResponse(503)])
    client = OpenAICompatibleLLMClient(
        http_client=stub,
        cache_dir=tmp_path,
        max_attempts=3,
        base_backoff_seconds=0.5,
        sleep=clock.sleep,
        monotonic=clock.monotonic,
    )

    with pytest.raises(LLMHTTPError) as exc_info:
        client.generate(LLMRequest(system_prompt="s", user_prompt="u"))

    assert exc_info.value.status_code == 503
    assert exc_info.value.attempts == 3
    assert len(stub.calls) == 3
    assert clock.sleeps == [0.5, 1.0]
    assert list(tmp_path.iterdir()) == []


def test_non_retryable_4xx_raises_immediately(llm_env: None, tmp_path: Path) -> None:
    clock = FakeClock()
    stub = StubHTTPClient([StubResponse(400)])
    client = OpenAICompatibleLLMClient(
        http_client=stub,
        cache_dir=tmp_path,
        sleep=clock.sleep,
        monotonic=clock.monotonic,
    )

    with pytest.raises(LLMHTTPError) as exc_info:
        client.generate(LLMRequest(system_prompt="s", user_prompt="u"))

    assert exc_info.value.status_code == 400
    assert exc_info.value.attempts == 1
    assert len(stub.calls) == 1
    assert clock.sleeps == []


def test_min_interval_enforced_between_calls(llm_env: None, tmp_path: Path) -> None:
    clock = FakeClock()
    stub = StubHTTPClient([completion(valid_content()) for _ in range(3)])
    client = OpenAICompatibleLLMClient(
        http_client=stub,
        cache_dir=tmp_path,
        min_interval_seconds=5.0,
        sleep=clock.sleep,
        monotonic=clock.monotonic,
    )

    client.generate(LLMRequest(system_prompt="s", user_prompt="first"))
    assert clock.sleeps == []

    client.generate(LLMRequest(system_prompt="s", user_prompt="second"))
    assert clock.sleeps == [5.0]

    client.generate(LLMRequest(system_prompt="s", user_prompt="third"))
    assert clock.sleeps == [5.0, 5.0]
    assert len(stub.calls) == 3


def test_min_interval_read_from_env(
    llm_env: None, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv(MIN_INTERVAL_ENV, "2.5")
    clock = FakeClock()
    stub = StubHTTPClient([completion(valid_content()), completion(valid_content())])
    client = OpenAICompatibleLLMClient(
        http_client=stub,
        cache_dir=tmp_path,
        sleep=clock.sleep,
        monotonic=clock.monotonic,
    )

    assert client.min_interval_seconds == 2.5
    client.generate(LLMRequest(system_prompt="s", user_prompt="one"))
    client.generate(LLMRequest(system_prompt="s", user_prompt="two"))

    assert clock.sleeps == [2.5]


def test_min_interval_and_retry_delay_combine(llm_env: None, tmp_path: Path) -> None:
    clock = FakeClock()
    stub = StubHTTPClient(
        [
            StubResponse(429, headers={"Retry-After": "0.2"}),
            completion(valid_content()),
        ]
    )
    client = OpenAICompatibleLLMClient(
        http_client=stub,
        cache_dir=tmp_path,
        min_interval_seconds=1.0,
        sleep=clock.sleep,
        monotonic=clock.monotonic,
    )

    client.generate(LLMRequest(system_prompt="s", user_prompt="u"))

    assert len(stub.calls) == 2
    assert clock.sleeps == [0.2, 0.8]


def test_cache_hit_skips_http_on_repeat_and_new_client(llm_env: None, tmp_path: Path) -> None:
    stub = StubHTTPClient([completion(valid_content())])
    client = OpenAICompatibleLLMClient(http_client=stub, cache_dir=tmp_path)
    request = LLMRequest(system_prompt="s", user_prompt="u")

    first = client.generate(request)
    second = client.generate(request)

    assert second == first
    assert len(stub.calls) == 1

    fresh_stub = StubHTTPClient([])
    fresh_client = OpenAICompatibleLLMClient(http_client=fresh_stub, cache_dir=tmp_path)
    third = fresh_client.generate(request)

    assert third == first
    assert fresh_stub.calls == []


def test_cache_is_keyed_by_request_content(llm_env: None, tmp_path: Path) -> None:
    stub = StubHTTPClient([completion(valid_content()) for _ in range(3)])
    client = OpenAICompatibleLLMClient(http_client=stub, cache_dir=tmp_path)

    client.generate(LLMRequest(system_prompt="s1", user_prompt="u"))
    client.generate(LLMRequest(system_prompt="s2", user_prompt="u"))
    client.generate(LLMRequest(system_prompt="s2", user_prompt="v"))

    assert len(stub.calls) == 3


def test_cache_key_includes_model_and_base_url_host(
    llm_env: None, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    request = LLMRequest(system_prompt="s", user_prompt="u")

    first_stub = StubHTTPClient([completion(valid_content())])
    first_client = OpenAICompatibleLLMClient(http_client=first_stub, cache_dir=tmp_path)
    first_client.generate(request)
    assert len(first_stub.calls) == 1

    monkeypatch.setenv(MODEL_ENV, "other-gemini-model")
    other_model_payload = {
        "sql": "SELECT 2",
        "tables_used": [],
        "assumptions": [],
    }
    second_stub = StubHTTPClient([completion(json.dumps(other_model_payload))])
    second_client = OpenAICompatibleLLMClient(http_client=second_stub, cache_dir=tmp_path)
    assert second_client.generate(request).sql == "SELECT 2"
    assert len(second_stub.calls) == 1
    assert second_stub.calls[0]["payload"]["model"] == "other-gemini-model"

    monkeypatch.setenv(BASE_URL_ENV, "https://other-provider.example/v1beta/openai/")
    other_host_payload = {
        "sql": "SELECT 3",
        "tables_used": [],
        "assumptions": [],
    }
    third_stub = StubHTTPClient([completion(json.dumps(other_host_payload))])
    third_client = OpenAICompatibleLLMClient(http_client=third_stub, cache_dir=tmp_path)
    assert third_client.generate(request).sql == "SELECT 3"
    assert len(third_stub.calls) == 1
    assert third_client.base_url_host == "other-provider.example"
    assert third_stub.calls[0]["url"].startswith("https://other-provider.example/")
    assert len(list(tmp_path.glob("*.json"))) == 3


def test_corrupt_cache_entry_is_a_miss_and_is_replaced(llm_env: None, tmp_path: Path) -> None:
    first_stub = StubHTTPClient([completion(valid_content())])
    client = OpenAICompatibleLLMClient(http_client=first_stub, cache_dir=tmp_path)
    request = LLMRequest(system_prompt="s", user_prompt="u")

    client.generate(request)
    cache_files = list(tmp_path.glob("*.json"))
    assert len(cache_files) == 1
    cache_files[0].write_text("{not valid json", encoding="utf-8")

    second_stub = StubHTTPClient([completion(valid_content())])
    fresh_client = OpenAICompatibleLLMClient(http_client=second_stub, cache_dir=tmp_path)
    response = fresh_client.generate(request)

    assert response.sql == "SELECT count(*) FROM analytics.orders"
    assert len(second_stub.calls) == 1
    assert "SELECT count(*)" in cache_files[0].read_text(encoding="utf-8")


def test_env_cache_dir_is_used_when_no_path_injected(
    llm_env: None, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    env_dir = tmp_path / "env-cache"
    monkeypatch.setenv("THEMIS_LLM_CACHE_DIR", str(env_dir))
    stub = StubHTTPClient([completion(valid_content())])
    client = OpenAICompatibleLLMClient(http_client=stub)

    client.generate(LLMRequest(system_prompt="s", user_prompt="u"))

    assert client.cache.directory == env_dir
    assert len(list(env_dir.glob("*.json"))) == 1
