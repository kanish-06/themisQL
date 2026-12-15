"""LLM client interface and OpenAI-compatible HTTP implementation."""

from __future__ import annotations

import datetime as dt
import json
import math
import os
import time
from collections.abc import Callable, Sequence
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Any, Protocol, runtime_checkable
from urllib.parse import urlsplit

import httpx
from pydantic import ValidationError

from themis_llm.cache import ResponseCache, build_cache_key, resolve_cache_dir
from themis_llm.models import (
    SQL_OUTPUT_SCHEMA,
    LLMConfigurationError,
    LLMHTTPError,
    LLMInvalidOutputError,
    LLMRequest,
    LLMRequestError,
    LLMResponse,
)

BASE_URL_ENV = "LLM_BASE_URL"
API_KEY_ENV = "LLM_API_KEY"
MODEL_ENV = "LLM_MODEL"
MIN_INTERVAL_ENV = "LLM_MIN_INTERVAL_SECONDS"
DEFAULT_MAX_TOKENS = 2048
DEFAULT_MAX_ATTEMPTS = 3
DEFAULT_BASE_BACKOFF_SECONDS = 1.0
DEFAULT_TIMEOUT_SECONDS = 60.0
JSON_SCHEMA_NAME = "sql_generation"
REFORMAT_INSTRUCTION = (
    "Your previous response was not valid JSON matching the required schema. "
    "Respond again with only a JSON object containing the keys sql, tables_used "
    "and assumptions. sql must be a string or null; tables_used and assumptions "
    "must be arrays of strings."
)


@runtime_checkable
class LLMClient(Protocol):
    """Typed interface implemented by fake and real SQL-generation clients."""

    def generate(self, request: LLMRequest) -> LLMResponse: ...


class OpenAICompatibleLLMClient:
    """Chat-completions client for OpenAI-compatible endpoints.

    Configuration comes from required ``LLM_BASE_URL``, ``LLM_API_KEY`` and
    ``LLM_MODEL`` environment variables (no defaults). ``LLM_MIN_INTERVAL_SECONDS``
    optionally enforces a minimum delay between request starts; it defaults to 0.
    Requests use temperature 0, request JSON-schema structured output and parse
    the assistant content through Pydantic. Invalid output gets exactly one
    reformat retry before raising :class:`LLMInvalidOutputError`.

    429 and 5xx responses retry with exponential backoff, or with the server's
    ``Retry-After`` delay when present, up to ``max_attempts`` HTTP attempts per
    model call. Tests inject an HTTP client, clock and sleep function.
    """

    def __init__(
        self,
        *,
        http_client: Any | None = None,
        cache_dir: Path | None = None,
        max_tokens: int = DEFAULT_MAX_TOKENS,
        max_attempts: int = DEFAULT_MAX_ATTEMPTS,
        base_backoff_seconds: float = DEFAULT_BASE_BACKOFF_SECONDS,
        min_interval_seconds: float | None = None,
        timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
        sleep: Callable[[float], None] = time.sleep,
        monotonic: Callable[[], float] = time.monotonic,
    ) -> None:
        base_url = _required_env(BASE_URL_ENV)
        api_key = _required_env(API_KEY_ENV)
        model = _required_env(MODEL_ENV)

        parsed_url = urlsplit(base_url)
        if parsed_url.scheme not in {"http", "https"} or not parsed_url.netloc:
            raise LLMConfigurationError(f"{BASE_URL_ENV} must be an absolute http(s) URL")

        if max_tokens < 1:
            raise LLMConfigurationError("max_tokens must be at least 1")
        if max_attempts < 1:
            raise LLMConfigurationError("max_attempts must be at least 1")
        _validate_non_negative_finite(base_backoff_seconds, "base_backoff_seconds")
        _validate_positive_finite(timeout_seconds, "timeout_seconds")

        if min_interval_seconds is None:
            resolved_min_interval = _read_min_interval_env()
        else:
            resolved_min_interval = _validate_non_negative_finite(
                min_interval_seconds, "min_interval_seconds"
            )

        self._base_url = base_url.rstrip("/")
        self._base_url_host = parsed_url.netloc.lower()
        self._api_key = api_key
        self._model = model
        self._max_tokens = max_tokens
        self._max_attempts = max_attempts
        self._base_backoff_seconds = base_backoff_seconds
        self._min_interval_seconds = resolved_min_interval
        self._timeout_seconds = timeout_seconds
        self._sleep = sleep
        self._monotonic = monotonic
        self._last_call_started: float | None = None
        self._cache = ResponseCache(resolve_cache_dir(cache_dir))
        self._http: Any = (
            http_client if http_client is not None else httpx.Client(timeout=timeout_seconds)
        )

    @property
    def model(self) -> str:
        return self._model

    @property
    def base_url_host(self) -> str:
        return self._base_url_host

    @property
    def min_interval_seconds(self) -> float:
        return self._min_interval_seconds

    @property
    def cache(self) -> ResponseCache:
        return self._cache

    def generate(self, request: LLMRequest) -> LLMResponse:
        if request.temperature != 0.0:
            raise LLMConfigurationError("OpenAICompatibleLLMClient requires temperature=0.0")

        key = build_cache_key(
            system_prompt=request.system_prompt,
            user_prompt=request.user_prompt,
            model=self._model,
            base_url_host=self._base_url_host,
            temperature=request.temperature,
            output_schema=SQL_OUTPUT_SCHEMA,
        )
        cached = self._cache.get(key)
        if cached is not None:
            return cached

        response = self._generate_with_reformat(request)
        self._cache.put(key, response)
        return response

    def _generate_with_reformat(self, request: LLMRequest) -> LLMResponse:
        messages: list[dict[str, str]] = [
            {"role": "system", "content": request.system_prompt},
            {"role": "user", "content": request.user_prompt},
        ]
        last_error: Exception | None = None

        for attempt in range(2):
            content = ""
            try:
                response_payload = self._post_with_retry(messages)
                content = _extract_message_content(response_payload)
                data = json.loads(content)
                return LLMResponse.model_validate(data)
            except (
                LLMInvalidOutputError,
                json.JSONDecodeError,
                ValidationError,
            ) as exc:
                last_error = exc
                if attempt == 1:
                    break
                messages = [
                    *messages,
                    {"role": "assistant", "content": content},
                    {"role": "user", "content": REFORMAT_INSTRUCTION},
                ]

        raise LLMInvalidOutputError(
            f"LLM output remained invalid after one reformat retry: {last_error}"
        ) from last_error

    def _build_payload(self, messages: Sequence[dict[str, str]]) -> dict[str, Any]:
        return {
            "model": self._model,
            "messages": list(messages),
            "temperature": 0,
            "max_tokens": self._max_tokens,
            "response_format": {
                "type": "json_schema",
                "json_schema": {
                    "name": JSON_SCHEMA_NAME,
                    "strict": True,
                    "schema": SQL_OUTPUT_SCHEMA,
                },
            },
        }

    def _post_with_retry(self, messages: Sequence[dict[str, str]]) -> Any:
        payload = self._build_payload(messages)
        for attempt in range(self._max_attempts):
            response = self._post_once(payload)
            status_code = int(response.status_code)

            if status_code == 429 or 500 <= status_code < 600:
                if attempt + 1 >= self._max_attempts:
                    raise LLMHTTPError(
                        f"LLM provider returned HTTP {status_code} after {attempt + 1} attempt(s)",
                        status_code=status_code,
                        attempts=attempt + 1,
                    )
                retry_after = _parse_retry_after(response)
                if retry_after is not None:
                    delay = retry_after
                else:
                    delay = self._base_backoff_seconds * (2**attempt)
                self._sleep(delay)
                continue

            if status_code < 200 or status_code >= 300:
                raise LLMHTTPError(
                    f"LLM provider returned HTTP {status_code}",
                    status_code=status_code,
                    attempts=attempt + 1,
                )

            try:
                return response.json()
            except (TypeError, ValueError) as exc:
                raise LLMInvalidOutputError(
                    f"LLM provider returned a non-JSON response body: {exc}"
                ) from exc

        raise LLMHTTPError(
            "LLM provider request exhausted retries",
            status_code=0,
            attempts=self._max_attempts,
        )

    def _post_once(self, payload: dict[str, Any]) -> Any:
        self._wait_for_min_interval()
        self._last_call_started = self._monotonic()
        try:
            return self._http.post(
                f"{self._base_url}/chat/completions",
                headers={
                    "Authorization": f"Bearer {self._api_key}",
                    "Content-Type": "application/json",
                },
                json=payload,
                timeout=self._timeout_seconds,
            )
        except httpx.HTTPError as exc:
            raise LLMRequestError(f"LLM provider request failed: {exc}") from exc

    def _wait_for_min_interval(self) -> None:
        if self._min_interval_seconds <= 0 or self._last_call_started is None:
            return
        elapsed = self._monotonic() - self._last_call_started
        remaining = self._min_interval_seconds - elapsed
        if remaining > 0:
            self._sleep(remaining)


def _required_env(name: str) -> str:
    value = os.environ.get(name)
    if value is None or not value.strip():
        raise LLMConfigurationError(f"{name} is required")
    return value.strip()


def _read_min_interval_env() -> float:
    raw = os.environ.get(MIN_INTERVAL_ENV)
    if raw is None or not raw.strip():
        return 0.0
    try:
        value = float(raw)
    except ValueError as exc:
        raise LLMConfigurationError(
            f"{MIN_INTERVAL_ENV} must be a non-negative finite number"
        ) from exc
    return _validate_non_negative_finite(value, MIN_INTERVAL_ENV)


def _validate_non_negative_finite(value: float, name: str) -> float:
    if not math.isfinite(value) or value < 0:
        raise LLMConfigurationError(f"{name} must be a non-negative finite number")
    return value


def _validate_positive_finite(value: float, name: str) -> float:
    if not math.isfinite(value) or value <= 0:
        raise LLMConfigurationError(f"{name} must be a positive finite number")
    return value


def _extract_message_content(payload: Any) -> str:
    if not isinstance(payload, dict):
        raise LLMInvalidOutputError("LLM completion response is not a JSON object")
    choices = payload.get("choices")
    if not isinstance(choices, list) or not choices:
        raise LLMInvalidOutputError("LLM completion response has no choices")
    first_choice = choices[0]
    if not isinstance(first_choice, dict):
        raise LLMInvalidOutputError("LLM completion choice is not a JSON object")
    message = first_choice.get("message")
    if not isinstance(message, dict):
        raise LLMInvalidOutputError("LLM completion choice has no message")
    content = message.get("content")
    if not isinstance(content, str):
        raise LLMInvalidOutputError("LLM completion message content is not a string")
    return content


def _get_header(headers: Any, name: str) -> str | None:
    if headers is None:
        return None
    getter = getattr(headers, "get", None)
    if callable(getter):
        value = getter(name)
        if isinstance(value, str):
            return value
    items = getattr(headers, "items", None)
    if callable(items):
        for key, value in items():
            if str(key).lower() == name.lower() and isinstance(value, str):
                return value
    return None


def _parse_retry_after(response: Any) -> float | None:
    raw = _get_header(getattr(response, "headers", None), "Retry-After")
    if raw is None:
        return None
    text = raw.strip()
    if not text:
        return None
    try:
        seconds = float(text)
    except ValueError:
        try:
            parsed = parsedate_to_datetime(text)
        except (TypeError, ValueError):
            return None
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=dt.UTC)
        seconds = (parsed - dt.datetime.now(dt.UTC)).total_seconds()
    if not math.isfinite(seconds):
        return None
    return max(0.0, seconds)
