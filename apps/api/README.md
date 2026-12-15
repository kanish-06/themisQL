# themisQL API

FastAPI application for the C0 walking skeleton. M1 Part B adds `POST /ask`; the
guardrail engine, state machine, audit store and frontend are later milestones.

## Endpoints

| Endpoint | Purpose |
| --- | --- |
| `GET /healthz` | Liveness only; needs no database or LLM configuration. |
| `GET /readyz` | Bounded `SELECT 1` against `target_db` and `app_db`. |
| `POST /ask` | Runs the C0 pipeline: full DDL → OpenAI-compatible LLM → AST guardrails → hardened executor. |

`POST /ask` request:

```json
{"question": "How many products are in the catalog?"}
```

The response includes `status`, generated `sql`, `tables_used`, `assumptions`,
`columns`, `rows`, `row_count`, `truncated`, total/LLM/execution latency, and
provenance (`config`, schema fingerprint, prompt hash, model, base URL host,
statement timeout, row cap, `guardrail_report` with checks/rewrites/warnings,
encoding, executor safety). `Decimal` cells are encoded as strings and
dates/timestamps as ISO-8601. Guardrail policy rejections return a structured
HTTP 200 terminal body with `status: "rejected_unsafe"`, `error_code`, `error`
and provenance `guardrail_report`.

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

## Safety boundary

Generated SQL must pass the pure AST guardrail engine (`validate_sql`) before
the executor accepts it as `ValidatedSQL`; only AST-serialized, LIMIT-rewritten
SQL executes. The `ask_readonly` role remains the authoritative DB-side
boundary. M2 steps 1–5 are implemented; the adversarial corpus, property fuzzing
and expanded sandbox integration tests are still in progress, so keep `/ask`
local until the M2 checkpoint is complete.

## Run and test

```bash
docker compose up --build -d
curl -fsS http://127.0.0.1:8000/readyz
uv run pytest apps/api/tests -q
```
