# themisQL LLM layer

`themis_llm` implements the typed `LLMClient` interface, an
`OpenAICompatibleLLMClient` for OpenAI-compatible chat-completions endpoints and
an on-disk response cache. The default target is Google's free Gemini API via its
OpenAI-compatible endpoint. No provider credentials or defaults are committed.

## Configuration

All configuration is read from the environment; `LLM_BASE_URL`, `LLM_API_KEY`
and `LLM_MODEL` are required and have no hard-coded defaults.

```bash
# Example values for Gemini through Google AI Studio's OpenAI-compatible API.
# Verify the exact base URL and model name in Google AI Studio's docs before
# use; the values below are examples and have not been verified.
LLM_BASE_URL=https://generativelanguage.googleapis.com/v1beta/openai/
LLM_API_KEY=replace-with-your-google-ai-studio-api-key
LLM_MODEL=gemini-2.5-flash

# Minimum seconds between outgoing request starts (0 disables the spacing).
LLM_MIN_INTERVAL_SECONDS=0
```

`LLM_BASE_URL` is the prefix before `/chat/completions`; a trailing slash is
accepted. The client also accepts an injected HTTP client, cache directory,
clock and sleep function for tests.

## Behavior

- Temperature is fixed at `0`. Requests use chat completions with
  `response_format: {"type": "json_schema", "json_schema": ...}` for
  `{sql, tables_used, assumptions}`.
- Assistant content is parsed as JSON and validated with Pydantic. Invalid
  output gets exactly one reformat retry, then raises `LLMInvalidOutputError`
  (a subclass of `LLMResponseError`).
- HTTP 429 and 5xx responses retry with exponential backoff, or use the
  `Retry-After` delay when present. Exhausted retries and non-retryable statuses
  raise `LLMHTTPError`.
- `LLM_MIN_INTERVAL_SECONDS` (or the constructor override) spaces outgoing
  calls to respect free-tier rate limits.
- Successful responses are cached atomically on disk under
  `~/.cache/themisql/llm` by default (`THEMIS_LLM_CACHE_DIR` overrides). The
  cache key is the SHA-256 of canonical JSON over system prompt, user prompt,
  model, base URL host, temperature and output schema. Corrupt entries count as
  misses.

## Tests

```bash
uv run pytest llm/tests -q
```

Tests stub the HTTP client and never make live API calls or use real keys.
