# themisQL LLM layer

`themis_llm` implements the typed `LLMClient` interface, an
`OpenAICompatibleLLMClient` for OpenAI-compatible chat-completions endpoints, an
on-disk response cache and deterministic C0 prompt assembly. The default target
is Google's free Gemini API via its OpenAI-compatible endpoint. No provider
credentials or defaults are committed.

## Configuration

All configuration is read from the environment; `LLM_BASE_URL`, `LLM_API_KEY`
and `LLM_MODEL` are required and have no hard-coded defaults.

```bash
# Example values for Gemini through Google AI Studio's OpenAI-compatible API.
# The base URL and gemini-3.1-flash-lite model were verified against the live
# endpoint on 2026-12-15, including JSON-schema response_format. Check Google AI
# Studio's docs and your account's model availability before relying on them.
LLM_BASE_URL=https://generativelanguage.googleapis.com/v1beta/openai/
LLM_API_KEY=replace-with-your-google-ai-studio-api-key
LLM_MODEL=gemini-3.1-flash-lite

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

## Prompt assembly (`prompts.py`)

`build_c0_prompts(question, ddl)` returns a frozen `LLMRequest` for the C0
baseline (`temperature=0`). It combines the fixed `SYSTEM_PROMPT` with a user
prompt containing the question and full analytics DDL.

- The system prompt requires exactly one read-only PostgreSQL query over the
  curated `analytics` schema and the JSON keys `sql`, `tables_used` and
  `assumptions`; it forbids DML/DDL, transaction commands, multiple statements
  and non-analytics schemas.
- Output is requested as JSON-schema structured output and validated with
  Pydantic by the client.
- Prompt text is deterministic: no timestamps, random values or live dates. It is
  part of the cache key via the system/user prompt fields.
- Prompts are advisory only. The untrusted output is not executed safely until
  the M2 guardrail engine exists; the M1 executor is localhost-only.

## Tests

```bash
uv run pytest llm/tests -q
```

Tests stub the HTTP client and never make live API calls or use real keys.
