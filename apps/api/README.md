# themisQL API

FastAPI application with the complete M7 pipeline: unified orchestration,
bounded repair, audit persistence, SSE streaming, grounded presenter, and typed
`C0`–`C3` config selection. The Next.js frontend (in `apps/web/`) consumes
these endpoints.

## Endpoints

| Endpoint | Purpose |
| --- | --- |
| `GET /healthz` | Liveness only; needs no database or LLM configuration. |
| `GET /readyz` | Bounded `SELECT 1` against `target_db` and `app_db`. |
| `POST /ask` | Runs the selected `C0`–`C3` pipeline and returns the typed grounded answer + provenance. |
| `POST /ask/stream` | Live SSE run (`transition` frames, then the same full typed `result` payload). |
| `GET /ask/{id}` | Persisted typed answer payload (legacy null payloads reconstruct metadata and SQL). |
| `GET /ask/{id}/events` | Replays persisted `transition` frames, emits the terminal `result`, then tails until done. |
| `POST /ask/{id}/replay` | One-click “Replay Without LLM”: revalidates/re-executes stored SQL and re-grounds the summary. |
| `GET /audit/{id}` | Raw append-only request/events/attempt/outcome audit inspection. |
| `POST /audit/{id}/replay` | Audit-namespace replay alias with optional row/timeout overrides. |

`POST /ask` request:

```json
{"question": "How many products are in the catalog?", "config": "c2"}
```

`config` is optional (`c0`, `c1`, `c2`, `c3`, case-insensitive); omitting it keeps
the legacy repair-capable C0 default. Responses include `summary`, structured
`grounding` verification (ungrounded summaries are dropped with
`summary_grounding_failed`), `clarification` chips for `NEEDS_CLARIFICATION`, SQL,
rows, `status`/`terminal_state`, attempts, events, warnings, and provenance
(`validated_sql`, `tables_used`, matched `metric_bindings`, `assumptions`,
`warnings`, `explain_summary`, `attempts_used`, `audit_id`, `replay_endpoint`,
schema fingerprint, prompt hash, model, base URL host, statement timeout, max
rows, `guardrail_report`). `Decimal` cells are encoded as strings and
dates/timestamps as ISO-8601. Guardrail policy rejections return a structured
HTTP 200 terminal body with `status: "rejected_unsafe"` and `REJECTED_COST`
returns structured cost hints. CORS allows `http://localhost:3000` and
`http://127.0.0.1:3000` by default (`CORS_ORIGINS` overrides the comma list).

## Configuration

- `TARGET_DATABASE_URL` — `ask_readonly` DSN for the target database.
- `APP_DATABASE_URL` — readiness check for the app database.
- `ASK_READONLY_STATEMENT_TIMEOUT` — injected from
  `infra/target-db/role_settings.env` by Compose; the executor applies it with
  `SET LOCAL`.
- `ASK_MAX_ROWS` — row cap for `/ask` (default 200); `fetchmany(max_rows + 1)`
  detects truncation.
- `ASK_REPAIR_ENABLED` / `ASK_REPAIR_WALL_CLOCK_SECONDS` — legacy C0 repair
  default controls when no explicit `config` preset is sent.
- `CORS_ORIGINS` — optional comma-separated browser origins; defaults to
  `http://localhost:3000,http://127.0.0.1:3000` for local Next.js development.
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
