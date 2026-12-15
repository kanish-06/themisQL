# themisQL API

FastAPI application for the C0 walking skeleton. M1 Part B adds `POST /ask`; the
guardrail engine, state machine, audit store and frontend are later milestones.

## Endpoints

| Endpoint | Purpose |
| --- | --- |
| `GET /healthz` | Liveness only; needs no database or LLM configuration. |
| `GET /readyz` | Bounded `SELECT 1` against `target_db` and `app_db`. |
| `POST /ask` | Runs the C0 pipeline: full DDL → OpenAI-compatible LLM → minimal executor. |

`POST /ask` request:

```json
{"question": "How many products are in the catalog?"}
```

The response includes `status`, generated `sql`, `tables_used`, `assumptions`,
`columns`, `rows`, `row_count`, `truncated`, total/LLM/execution latency, and
provenance (`config`, schema fingerprint, prompt hash, model, base URL host,
statement timeout, row cap, encoding, executor safety). `Decimal` cells are
encoded as strings and dates/timestamps as ISO-8601.

## Configuration

- `TARGET_DATABASE_URL` — `ask_readonly` DSN for the target database.
- `APP_DATABASE_URL` — readiness check for the app database.
- `ASK_READONLY_STATEMENT_TIMEOUT` — injected from
  `infra/target-db/role_settings.env` by Compose; the executor applies it with
  `SET LOCAL`.
- `ASK_MAX_ROWS` — row cap for `/ask` (default 200); `fetchmany(max_rows + 1)`
  detects truncation.
- `LLM_BASE_URL`, `LLM_API_KEY`, `LLM_MODEL` — required only for `/ask`.
- `LLM_MIN_INTERVAL_SECONDS` — optional spacing between provider calls.
- `THEMIS_LLM_CACHE_DIR` — response cache directory (Compose uses a named
  volume).

Without LLM configuration the API still starts; `/healthz` and `/readyz` work and
`/ask` returns a structured HTTP 503 `llm_not_configured`.

## CLI

```bash
# Via a running API
uv run themis-ask "How many products are in the catalog?"

# In-process C0 (needs TARGET_DATABASE_URL and LLM env)
uv run themis-ask --local "How many products are in the catalog?"
```

## Safety: unsafe beyond localhost

M1 executes model-generated SQL without an AST guardrail. `POST /ask` and
`themis-ask --local` are local-development surfaces only; do not expose them
until M2 adds parsing, policy, LIMIT rewriting and catalog protection.

## Run and test

```bash
docker compose up --build -d
curl -fsS http://127.0.0.1:8000/readyz
uv run pytest apps/api/tests -q
```
