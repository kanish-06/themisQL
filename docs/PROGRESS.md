# themisQL Progress

_Updated 2026-12-16. Fresh-session handoff: no chat history is needed._

## 1. Status

**M0, M1, M2, M3, M4, M5, M6 and M7 are complete locally.** M5 completes the versioned semantic catalogs, glossary-aware C2 prompt context, AST conformance checking/repair and the offline semantic linter. **M6 (Cost & Latency Gate) is complete locally:** the `EXPLAIN (FORMAT JSON)` plan parser, read-only explainer, cost rules/thresholds, `CostGateStage`, `C3_CONFIG`, orchestrator cost-gate wiring, `003_cost_summary.sql` audit persistence, `themis-eval --config c3`, real-PostgreSQL integration tests and documentation are done. **M7 (Presenter Grounding, Web Frontend & Final Evaluation) is complete locally:** deterministic grounded presenter with programmatic numeric/entity verification, append-only `answer_payload` JSONB persistence, unified typed API contracts (`POST /ask`, `POST /ask/stream`, `GET /ask/{id}`, `POST /ask/{id}/replay`, `GET /ask/{id}/events`, `GET /audit/{id}`, `POST /audit/{id}/replay`), `C0`–`C3` config selection, CORS for local Next.js, and a working Next.js + TypeScript + Tailwind frontend with live SSE pipeline timeline, provenance drawer, replay button, and clarification/unsafe/cost state handling. The LLM provider is OpenAI-compatible with Gemini's free tier as the default target; see the provider caveats below.

### M1 Part A delivered (committed as `3219a83`)

- **`themis_llm` (`llm/`):** typed `LLMClient` protocol plus `LLMRequest`/`LLMResponse` models and the fixed SQL JSON schema (`sql`, `tables_used`, `assumptions`). `OpenAICompatibleLLMClient` uses plain `httpx` against an OpenAI-compatible chat-completions endpoint (default target: Google Gemini free tier through Google AI Studio's OpenAI-compatible API), with temperature 0 and required `LLM_BASE_URL`, `LLM_API_KEY` and `LLM_MODEL` (no defaults). It requests JSON-schema structured output, validates with Pydantic, performs one automatic reformat retry on invalid output, then raises `LLMInvalidOutputError`. HTTP 429/5xx responses retry with exponential backoff or `Retry-After`, and `LLM_MIN_INTERVAL_SECONDS` enforces a configurable minimum delay between request starts. On-disk cache is keyed by SHA-256 of canonical JSON over system prompt, user prompt, model, base URL host, temperature and output schema; writes are atomic; corrupt entries count as misses; default directory is `~/.cache/themisql/llm`, overridable by `THEMIS_LLM_CACHE_DIR` or injected `Path`. Gemini example values are documented in `llm/README.md` and `.env.example` as unverified placeholders. Unit tests use a fake client and a stub HTTP client only — no live API calls or real credentials.
- **`themis_core.config`:** `SchemaMode` (`full_ddl`, future `pruned`) and frozen `PipelineConfig` with the C0 preset only (`full_ddl`, `False`, `False`, `False`). Any non-C0 setting raises `PipelineConfigNotImplementedError`; unknown modes raise `ValueError`.
- **`themis_eval` (`eval/`):** Pydantic `EvalCase` schema and YAML loader (unique ids; `validation_status` defaults to `unvalidated`), `ResultSet`/`compare_results` comparator with strict and lenient modes, typed JSONL `CaseResult` records, and deterministic Markdown report grouped by split/tag/difficulty/verdict.
- **Draft cases:** `eval/cases/m1_draft.yaml` has 12 answer-type `dev` cases (initially all `unvalidated`; Steps 7–10 later validated all 12): 3 single-table, 5 multi-join, 4 trap-dependent (integer cents + `stat_cd`, `is_test`, refund fan-out, UTC vs local date). Exactly one case (`m1_recent_products_top5`) is `order_sensitive: true`; all top-N cases have deterministic tie-breakers and every case has trap/why-correct notes.
- **Packaging:** `llm` and `eval` added as workspace packages (`themis-llm`, `themis-eval`), root pytest/mypy paths updated, `uv.lock` refreshed with `httpx` and `pyyaml` (`anthropic` removed). No Compose, backend, seed, infra, existing tests or CI files changed.

### M1 Part B Steps 1–6 delivered (uncommitted)

- **`themis_core.role_settings` (`core/src/themis_core/role_settings.py`):** resolves `ASK_READONLY_STATEMENT_TIMEOUT` from explicit value → env → `THEMIS_ROLE_SETTINGS_FILE` → `infra/target-db/role_settings.env`, with strict PostgreSQL-duration validation. The `3s` constant remains single-sourced in that file; Compose injects it into the API via `env_file`.
- **`themis_core.executor` (`executor.py`):** minimal read-only executor for `TARGET_DATABASE_URL`. Every call runs explicit `BEGIN READ ONLY`, `SET LOCAL statement_timeout`, `fetchmany(max_rows + 1)` for truncation detection, and unconditional `ROLLBACK`/close in `finally`. Module and function docstrings state **UNSAFE BEYOND LOCALHOST** because the AST guardrail engine is not built until M2.
- **`themis_core.schema` (`schema.py`):** introspects `analytics` views, column names/types/comments from `pg_catalog`, renders deterministic synthetic full DDL for C0, and computes a SHA-256 schema fingerprint. View bodies/`warehouse` references are not exposed.
- **`themis_llm.prompts` (`llm/src/themis_llm/prompts.py`):** deterministic system/user prompt assembly instructing the model to return exactly `{sql, tables_used, assumptions}` with one read-only analytics query. No dynamic dates or timestamps, so prompt hashes/cache keys are reproducible.
- **`themis_core.pipeline` (`pipeline.py`):** shared C0 path used by `/ask` and (next) the eval runner: full DDL → `LLMClient` → executor, returning SQL, rows, truncation, latencies, schema/prompt hashes, model/host, C0 config and statement timeout.
- **`themis_api.ask` / `themis_api.cli` (`ask.py`, `cli.py`):** `POST /ask` returns structured JSON with SQL, rows, truncation, latency and provenance; `themis-ask` runs remote `/ask` or `--local` in-process C0. API `Decimal` values serialize as strings and dates as ISO-8601 (`row_encoding` in provenance).
- **Compose/API wiring:** API receives the role statement timeout, `ASK_MAX_ROWS` (default 200) and pass-through `LLM_*` values; the LLM response cache is a named volume at `/home/themis/.cache/themisql/llm`. Without LLM env, `/healthz`/`/readyz` stay up and `/ask` returns a structured 503 `llm_not_configured`.
- **Still open:** Steps 7–10 were completed in the next subsection; no Part B implementation work remains before review/commit.

### M1 Part B Steps 7–10 delivered (uncommitted)

- **`themis_eval.validation` (`eval/src/themis_eval/validation.py`):** validates every gold statement by executing it twice in independent read-only transactions through `themis_core.executor.execute_readonly`. A case is `validated` only when both runs execute cleanly, are not truncated at the validation row cap, and agree under the strict comparator using the case's `order_sensitive` and `numeric_tolerance` settings. Failures are reported per case and marked `invalid`.
- **Line-preserving status writer:** `update_validation_statuses` rewrites only the scalar value of existing `validation_status` keys; indentation, key order, comments and unrelated lines are preserved. The CLI applies it only with `--write`.
- **`themis_eval.cli` (`eval/src/themis_eval/cli.py`):** `themis-eval validate` and `themis-eval baseline` subcommands. The console script is declared in `eval/pyproject.toml`; the baseline subcommand writes Markdown + JSONL reports and prints the summary metrics.
- **`themis_eval.baseline` (`eval/src/themis_eval/baseline.py`):** calls the production `themis_core.pipeline.run_c0` for every selected case, executes each gold SQL against the same read-only views, compares predicted versus gold with the shared strict/lenient comparator, and records `CaseResult` rows plus a `BaselineSummary`. The production `OpenAICompatibleLLMClient` keeps the on-disk response cache enabled by default.
- **Report provenance (`eval/src/themis_eval/report.py`):** optional `ReportProvenance` header (config, cases file, split, model, provider host, schema fingerprint, statement timeout, max rows) plus an execution-metrics section (valid-SQL rate, latency p50/p95). Existing report behavior remains backwards compatible when provenance is omitted.
- **Gold validation result:** all **12/12** `eval/cases/m1_draft.yaml` cases executed cleanly twice against the seeded `analytics` views and now carry `validation_status: validated`. The update changed only the 12 status values.
- **C0 baseline result (dev split, live Gemini endpoint):** **strict 10/12 (83.3%)**, **lenient 10/12 (83.3%)**, **valid SQL 12/12 (100%)**, **0 errors**. Mean latency **3451.5 ms**, p50 **3809.9 ms**, p95 **6575.6 ms** (the first case was a cache hit from the preflight call). Reports: `eval/reports/c0_baseline.md` and `eval/reports/c0_baseline.jsonl`.
- **Mismatches:** `m1_orders_by_status` and `m1_shipping_cost_by_carrier_us`. Both model answers added `is_test = false` filters that the gold questions did not request: the first asks for every curated order by stored status code, and the second asks for US customers without a test-account qualifier. These are genuine over-filtering errors, not comparator failures.
- **Provider check:** Google's OpenAI-compatible endpoint accepted the `json_schema` `response_format` with `strict: true`; no HTTP 400 schema rejection occurred. The live model was `gemini-3.1-flash-lite` at `generativelanguage.googleapis.com`, with `LLM_MIN_INTERVAL_SECONDS=4`. No token usage is available yet, so JSONL `input_tokens`/`output_tokens` remain `null`.

### M2 Steps 1–9 (delivered, uncommitted)

- **Step 1 delivered:** `sqlglot==30.40.0` and `pglast==8.9` added to `themis-core`; locked `faker==40.69.0`, `numpy==2.5.5`, `tzdata==2026.6` unchanged and `seed/tests/test_generator.py` still passes (5 passed). New pure guardrail package with typed report/rejection models, sqlglot Postgres parsing, comment stripping, pglast statement count/type cross-check, and post-serialization pglast validation. `core/tests/test_guardrails_parse.py` 8 passed; ruff/mypy clean.
- **Step 2 delivered:** `guardrails/policy.py` enforces allowed roots (`SELECT`/set ops/CTE-to-`SELECT`), rejects DML/DDL/COPY/SET/transaction/`SELECT INTO`/locking/data-modifying CTEs, strict function allowlist with explicit denylist (including `lo_*`/`dblink*` prefixes) and `generate_series` cost flag, CTE-aware relation policy allowing only curated `analytics` views while blocking catalogs/PII, and PII column/wildcard rejection. `core/tests/test_guardrails_policy.py` 27 passed; ruff/mypy clean.
- **Step 3 delivered:** `guardrails/schema_check.py` provides static column qualification against `SchemaSnapshot` with advisory fallback for unresolvable constructs. `guardrails/rewrite.py` injects/clamps outermost `LIMIT` and wraps set operations in a subselect; `guardrails/engine.py` emits `GuardrailReport`, serializes only from the rewritten AST, re-parses final SQL with pglast (including SELECT root), and mints `ValidatedSQL` through a module-private token. Package root exports added. All 47 guardrail parser/policy/engine tests pass; ruff/mypy clean.
- **Step 4 delivered:** `executor.py` now accepts only guardrail-minted `ValidatedSQL` (raw strings raise `TypeError`), keeps `BEGIN READ ONLY`, `SET LOCAL statement_timeout`, `fetchmany(max_rows + 1)` and unconditional `ROLLBACK`, and adds a daemon timer watchdog calling `connection.cancel()` as an app-side timeout backstop. Executor unit tests and existing integration executor callers updated; 8 unit tests pass.
- **Step 5 delivered:** `run_c0` validates candidate SQL before execution, returns structured `rejected_unsafe` results with error code/message/report and never executes rejected SQL; `POST /ask` exposes the structured terminal state and attaches the `GuardrailReport` to provenance; provenance safety marker is now `ast_guardrail_validated_readonly`. Eval gold validation and baseline execute only guardrail-validated gold SQL; gold validation passes its `10_000` row cap into LIMIT rewriting so valid gold queries are not truncated. Local non-integration suite: **215 passed**; integration suite: **14 passed**; ruff format/check and mypy clean.
- **Step 6 delivered:** `core/tests/corpus/guardrail_corpus.yaml` contains **216 labeled cases** (107 `allow`, 109 `reject`) across 24 categories, including valid `SELECT *` on non-PII views, CTEs, recursive CTEs, set operations, window functions, joins/LATERAL, LIMIT clamping and comment/dollar-quote edge cases; adversarial coverage includes stacked statements, comment tricks, dollar quoting, Unicode confusables, writable/data-modifying CTEs, `COPY ... PROGRAM`, forbidden functions (`pg_sleep`, `pg_read_file`, `dblink*`, `lo_*`, `set_config`, etc.), `pg_catalog`/`information_schema`/`warehouse` probing, PII columns and PII-flagged wildcards. `core/tests/test_guardrails_corpus.py` re-parses every allowed output in both sqlglot and pglast, requires a single read-only SELECT/set-op root with an outermost LIMIT and zero forbidden nodes/functions, and asserts every rejection matches an expected stable code. Corpus + meta tests: **220 passed**.
- **Step 7 delivered:** `hypothesis>=6.100` (locked at **6.177.0**) added to the dev dependency group without changing any existing pin (`faker==40.69.0`, `numpy==2.5.5`, `tzdata==2026.6`, `sqlglot==30.40.0`, `pglast==8.9` all unchanged; `seed/tests/test_generator.py` still passes). `core/tests/test_guardrails_properties.py` fuzzes arbitrary Unicode, SQL token fragments, comment/quote injections, structural mutations and LIMIT mutations. It asserts `validate_sql` only raises typed `GuardrailRejection` and every minted `ValidatedSQL` re-parses in both sqlglot and pglast as one read-only SELECT/set-op root with an outermost LIMIT, no forbidden nodes and only allowlisted functions. Fuzzing found a real serialization hole (`SELECT` plus injected LIMIT could serialize to SQL that pglast accepted but sqlglot could not re-parse); `verify_pglast_output` now revalidates the final output with **both** parsers.
- **Step 8 delivered:** `tests/integration/test_guardrail_sandbox.py` runs against real PostgreSQL 16 via testcontainers. It proves INSERT/UPDATE/DELETE/DROP/CREATE as `ask_readonly` still fail with SQLSTATE `42501` after `SET default_transaction_read_only = off`; runs `validate_sql` → `execute_readonly` end-to-end over curated `analytics` joins; verifies a requested `LIMIT 5000` is clamped to 4 before execution; and verifies the executor enforces a `100ms` statement timeout (`57014`). The existing statement-timeout integration upper bound was widened to tolerate container scheduling jitter; all integration tests pass.
- **Step 9 delivered:** M2 handoff checks are green locally: `ruff format --check .` (83 files), `ruff check .`, `mypy` (70 source files), `pytest -m "not integration"` (**441 passed**, 22 deselected) and `pytest -m integration` (**22 passed**, 441 deselected). README files and this handoff document record the final corpus size, test counts and sandbox verification.

### M3 Steps 1–4 (delivered locally, uncommitted)

- **Step 1 delivered:** `core/src/themis_core/orchestration/` now contains the explicit typed FSM (`state_machine.py`), transition-event models/sinks (`events.py`) and pluggable stage hooks (`stages.py`). `RunState` covers the full plan §4 path plus `DONE_WITH_WARNINGS`, `NEEDS_CLARIFICATION`, `OUT_OF_SCOPE`, `REJECTED_UNSAFE`, `REJECTED_COST` and `FAILED_UNREPAIRABLE`; `TERMINAL_STATES` has no outgoing transitions. Every transition increments a monotonic per-request `seq` and emits one `TransitionEvent` to the supplied sink. C0 hooks are no-op triage, full-DDL context, green pass-through cost check and structured pass-through presenter.
- **Step 2 delivered:** `orchestration/failures.py` implements the complete `FailureClass` taxonomy and deterministic mapping from guardrail rejections (`POLICY_HARD` security event, `POLICY_SCOPE` once, `PARSE_ERROR`/`UNKNOWN_IDENTIFIER` repairable) and executor failures (`TIMEOUT`, transient `INFRA`, repairable `DB_ERROR`). `orchestration/repair.py` enforces **3 total generation attempts**, a 60-second default wall-clock cap, once-only `POLICY_SCOPE`/`TIMEOUT`, never-repairable `POLICY_HARD`/`EMPTY_RESULT`, and normalized sqlglot-AST fingerprints with a whitespace-text fallback for unparseable SQL. `sanitization.py` is shared by the executor and repair loop and redacts DSNs, hosts, IPs, absolute paths, duplicate-key row values, `DETAIL`/`CONTEXT` sections and invalid-input literals. `PipelineConfig` now supports `repair=True` / `C0_REPAIR_CONFIG`; pruned schema, glossary and cost gate still fail loudly. `ExecutionError` now carries `transient` for infrastructure classification.
- **Step 3 delivered:** `themis_llm.repair_prompts` builds deterministic repair requests from the question, previous SQL, failure class, sanitized error and DDL, with attempt numbers and no timestamps. The C0 system prompt is reused with explicit repair-mode rules. `build_repair_prompts` is exported from `themis_llm`.
- **Step 4 delivered:** `infra/app-db/migrations/001_audit.sql` creates `audit.requests`, `audit.events`, `audit.attempts` and `audit.outcomes`, plus `public.schema_migrations`. `audit.events.seq` is a monotonic per-request primary-key component for SSE replay; `audit.attempts` includes required `prompt_tokens`/`completion_tokens` nullable columns for later provider usage. Triggers reject `UPDATE`/`DELETE` on all four audit tables (SQLSTATE `55000`). `orchestration/audit.py` provides typed records, `AuditStore`/`NullAuditStore`/`PostgresAuditStore`, and ordered reads; `orchestration/replay.py` revalidates and re-executes the last recorded validated SQL without calling the LLM. The same migration is mounted into the app-db init directory and applied idempotently by `themis_api.migrations.apply_migrations` at startup (Step 6 wiring will call it from the API lifespan). No third-party dependency was added and `uv.lock` was not changed.

### Checks that passed locally (M1 Part B Steps 1–10)

- `uv sync --all-packages` — rebuilt/installed the new `themis-eval` console script (`themis-eval --help` OK).
- `uv run themis-eval validate --cases eval/cases/m1_draft.yaml --write` — **12/12 validated**; only the 12 `validation_status` values changed in the YAML.
- `uv run themis-eval baseline --cases eval/cases/m1_draft.yaml --split dev --markdown eval/reports/c0_baseline.md --jsonl eval/reports/c0_baseline.jsonl` — **10/12 strict, 10/12 lenient, 12/12 valid SQL, 0 errors**; reports written.
- `uv run ruff format --check .` — **70 files already formatted**.
- `uv run ruff check .` — **All checks passed**.
- `uv run mypy` — **no issues in 57 source files**.
- `uv run pytest -m "not integration"` — **160 passed**, 14 deselected (includes 6 new baseline and 9 new validation tests).
- `uv run pytest -m integration` — **14 passed** using real testcontainers/PostgreSQL 16.
- `docker compose ps` — target-db/app-db/api all **healthy**.
- `curl -fsS http://127.0.0.1:8000/readyz` — HTTP 200 `{"status":"ok","databases":{"target_db":true,"app_db":true}}`.
- Earlier Part B checks remain valid: `uv sync --locked --all-packages`, seed determinism (**5 passed**), `docker compose config --quiet`, first boot/seed, and the offline `llm_not_configured` 503 path.
- GitHub Actions CI has not been re-run since these changes.

### Checks that passed locally (M2 Steps 1–9)

- `uv sync --locked --all-packages` — lock is consistent after adding Hypothesis; existing pins unchanged.
- `uv run pytest seed/tests/test_generator.py -q` — **5 passed**; seed digest unaffected.
- `uv run pytest core/tests/test_guardrails_corpus.py -q` — **220 passed** (216 corpus cases + 4 corpus meta-tests).
- `uv run pytest core/tests/test_guardrails_properties.py -q` — **6 passed** (Hypothesis).
- `uv run ruff format --check .` — **83 files already formatted**.
- `uv run ruff check .` — **All checks passed**.
- `uv run mypy` — **no issues in 70 source files**.
- `uv run pytest -m "not integration"` — **441 passed**, 22 deselected.
- `uv run pytest -m integration` — **22 passed** in real testcontainers/PostgreSQL 16.
- `tests/integration/test_guardrail_sandbox.py` alone — **8 passed** (5 direct-write probes + 3 end-to-end guardrail/executor checks).
- GitHub Actions CI has not been re-run since these changes.

### Checks that passed locally (M3 Steps 1–4)

- `uv run pytest core/tests/test_state_machine.py core/tests/test_stages.py core/tests/test_failures.py core/tests/test_repair.py core/tests/test_audit_store.py core/tests/test_config.py core/tests/test_executor.py llm/tests/test_repair_prompts.py llm/tests/test_prompts.py -q` — **82 passed**.
- `uv run pytest tests/integration/test_audit_persistence_replay.py -m integration -q` — **6 passed** against real `pgvector/pgvector:0.8.7-pg16-bookworm` app-db plus the seeded PostgreSQL 16 target DB. Covers idempotent migrations, required token columns, event ordering, persistence, replay and append-only `UPDATE`/`DELETE` rejection.
- `uv run pytest -m "not integration" -q` — **498 passed**, 28 deselected (the full non-integration suite).
- `uv run ruff format --check .` — **102 files already formatted**.
- `uv run ruff check .` — **All checks passed**.
- `uv run mypy` — **no issues in 89 source files**.
- `docker compose config --quiet` — **passed** with the audit migration mount.
- `uv.lock` is unchanged; no third-party dependency was added.

### M3 Steps 5–7 (delivered locally, uncommitted)

- **Step 5 delivered:** `core/src/themis_core/orchestration/orchestrator.py` wires the typed FSM, stage hooks (`TRIAGE`, `CONTEXT_BUILD`, `COST_CHECK`, `PRESENT`), `LLMClient` generation, M2 `validate_sql`, `execute_readonly`, bounded repair loop (`RepairLedger` + `repair_prompts`), `INFRA` backoff retries outside the repair budget, event emission, and `AuditStore` persistence. `core/src/themis_core/pipeline.py` now exposes `run_pipeline` (unified M3 path) and `run_c0` (single-shot `C0_CONFIG` wrapper). `eval/src/themis_eval/baseline.py` and `cli.py` updated to keep `C0` single-shot by default while supporting `--repair` / `--repair-wall-clock-seconds` flags. `core/tests/test_orchestrator.py` (15 tests) covers FSM transitions, 3-attempt total cap, wall-clock cap, immediate `REJECTED_UNSAFE` on `POLICY_HARD`, once-only repair on `POLICY_SCOPE`/`TIMEOUT`, duplicate normalized AST abort, `EMPTY_RESULT` → `DONE_WITH_WARNINGS`, `INFRA` retries not charged to budget, and injected-fault repairs (`UNKNOWN_IDENTIFIER` bad column and `DB_ERROR` type mismatch).

- **Step 6 delivered:** FastAPI lifespan in `apps/api/src/themis_api/main.py` now calls `apply_migrations` at startup. `apps/api/src/themis_api/events.py` provides SSE formatting, `EventBroker`, `stream_persisted_events` (replay + tail), and `stream_execution`. `apps/api/src/themis_api/audit_api.py` exposes `GET /ask/{request_id}/events` (SSE replay/tail), `POST /ask/stream` (SSE execution), updated `POST /ask` returning `request_id`, `terminal_state`, `attempts`, `events`, `warnings`, and legacy `status`, plus `GET /audit/{request_id}` (inspect stored request, events, attempts, outcome) and `POST /audit/{request_id}/replay` (revalidate and re-execute recorded final SQL without LLM). `apps/api/src/themis_api/config.py` adds `ASK_REPAIR_ENABLED` (default `true`) and `ASK_REPAIR_WALL_CLOCK_SECONDS` (default `60.0`). Unit tests in `apps/api/tests/` updated for new dependencies and response shapes.

- **Step 7 delivered:** `tests/integration/test_orchestrator_audit.py` (12 tests) verifies real `target_db` + `app_db` execution using fake LLM clients: full happy path, injected DB fault repair across attempts, audit persistence, SSE event ordering, and audit replay (including schema-fingerprint drift detection).

### Checks that passed locally (M3 Steps 5–7)

- `uv run pytest seed/tests/test_generator.py -q` — **5 passed**; seed digest unaffected.
- `uv run ruff format --check .` — **107 files already formatted**.
- `uv run ruff check .` — **All checks passed**.
- `uv run mypy` — **no issues in 94 source files**.
- `uv run pytest -m "not integration" -q` — **525 passed**, 28 deselected (the full non-integration suite).
- `uv run pytest -m integration -q` — **28 passed** in real testcontainers/PostgreSQL 16.
- `docker compose up --build -d` + `/readyz` — **healthy**; `POST /ask`, `GET /ask/{id}/events`, `POST /ask/stream`, `GET /audit/{id}`, `POST /audit/{id}/replay` all respond correctly.
- `uv.lock` is unchanged; no third-party dependency was added.

### M4 Steps 1–4 (delivered locally, uncommitted)

- **Step 1 (Dependencies & App-DB Migration):**
  - Added `pgvector>=0.3` and `rank-bm25>=0.2` to `themis-core` dependencies (existing pins unchanged).
  - Created idempotent migration `infra/app-db/migrations/002_schema_index.sql` with tables for indexed tables, columns, embeddings, fingerprints, and join edges. Uses shared `EMBEDDING_DIM = 256` constant.
  - Added `core/src/themis_core/index/schema.py` with `IndexedTable`, `IndexedColumn`, `JoinEdge`, `SchemaIndexSnapshot`, `RetrievalResult` models.

- **Step 2 (Offline Schema Introspection & Indexer):**
  - `core/src/themis_core/index/introspect.py`: Extended introspection for FK/join metadata, `pg_stats`/row counts, capped low-cardinality sample values (with PII exclusion and view-aware fallback to `DISTINCT` sampling).
  - `core/src/themis_core/index/sanitize.py`: Comment and sample value sanitization (length caps + prompt-injection pattern stripping per Plan §5.1).
  - `core/src/themis_core/index/embed.py`: `EmbeddingClient` protocol with `DeterministicHashEmbedder` (offline/tests) and `OpenAICompatibleEmbedder` (production).
  - `core/src/themis_core/index/build.py`: Offline indexer CLI storing to `app_db`.

- **Step 3 (Hybrid Retrieval & FK-Graph Pruning):**
  - `core/src/themis_core/index/retrieve.py`: `SchemaRetriever` with hybrid BM25 + vector similarity, dynamic k-widening when scores weak/tied.
  - `core/src/themis_core/index/graph.py`: FK/join graph from naming conventions + base FK cross-check, BFS shortest-path bridge table expansion.
  - `core/src/themis_core/index/prune.py`: Token-budget capping (~8 tables), compact DDL rendering with comments, FK hints, capped enum samples.
  - Unit tests: `test_introspect.py`, `test_sanitize.py`, `test_retrieve.py`, `test_graph.py`, `test_prune.py` (81 tests total).

- **Step 4 (Pruned Context Builder & C1 Config):**
  - `core/src/themis_core/orchestration/stages.py`: Added `PrunedContextBuilder` hook using `render_pruned_ddl_for_pipeline`.
  - `core/src/themis_core/config.py`: Added `C1_CONFIG` preset (PRUNED, glossary=off, repair=off, cost_gate=off); PRUNED schema mode now supported.
  - Updated `test_stages.py`, `test_config.py`.

### Checks that passed locally (M4 Steps 1–4)

- `uv sync --all-packages` — `pgvector==0.5.1`, `rank-bm25==0.2.2`, `tiktoken==0.14.0` installed.
- `uv run pytest core/tests/test_introspect.py core/tests/test_sanitize.py core/tests/test_retrieve.py core/tests/test_graph.py core/tests/test_prune.py core/tests/test_stages.py core/tests/test_config.py -v` — **81 passed**.
- `uv run pytest -m "not integration" -q` — **592 passed**, 28 deselected.
- `uv run ruff format --check .` — **All files formatted**.
- `uv run ruff check .` — **All checks passed**.
- `uv run mypy` — Core implementation clean; remaining errors only in test fixtures (generator types, rank_bm25 stubs).

### Expected values

- `SELECT count(*) FROM analytics.orders` -> **45964** (raw orders 50000; hidden for 562 soft-deleted customers: 4036).
- Seed summary: 50,000 orders, 18,000 customers, 96,583 order items, 5,776 refunds, 6,000 subscriptions.
- `/readyz` -> HTTP 200 with `{"status":"ok","databases":{"target_db":true,"app_db":true}}`.
- All golden numbers live in `seed/golden_aggregates.json` and are documented in `seed/data_card.md`.

## 2. Decisions and deviations from `themis-ql-plan.md`

- **§5.3 correction applied:** the privilege model is the DB-side boundary. Role-level GUCs (`statement_timeout`, `default_transaction_read_only`, etc.) are session-settable defaults and defense in depth, not a tamper-proof sandbox. The privilege test runs `SET default_transaction_read_only = off` and still expects INSERT/UPDATE/DELETE/DROP/CREATE to fail with SQLSTATE `42501`. Catalog probes (`pg_catalog`/`information_schema`) cannot be revoked from a normal role without breaking PostgreSQL; that protection belongs to the future AST guardrail layer.
- **Role settings:** `ask_readonly` has LOGIN, NOSUPERUSER, NOCREATEDB, NOCREATEROLE, NOINHERIT, NOREPLICATION, NOBYPASSRLS, CONNECTION LIMIT 10; only CONNECT on the database, USAGE on `analytics`, SELECT on its views. GUC defaults: `default_transaction_read_only=on`, `statement_timeout=3s`, `lock_timeout=1s`, `idle_in_transaction_session_timeout=5s`, `temp_file_limit=64MB`, `work_mem=8MB`, `search_path=analytics, pg_catalog`. PUBLIC defaults are revoked on the database, `public`, and both schemas. The password is injected from env; no secret is committed.
- **Statement-timeout single source:** `ASK_READONLY_STATEMENT_TIMEOUT=3s` lives in `infra/target-db/role_settings.env`. `bootstrap.sh` passes it as a psql variable to `infra/target-db/sql/10_roles.sql`; `tests/integration/integration_support.py` reads the same file for the timeout test and settings assertion; `themis_core.role_settings` reads it from the environment (injected by Compose) or the file (local dev) for executor `SET LOCAL`.
- **Lifecycle:** `infra/target-db/bootstrap.sh` creates role and schemas only on fresh init (CREATE ROLE is intentionally not idempotent). The one-shot `seed` service runs every `up`, drops/recreates `warehouse` and `analytics`, COPYs rows, recreates views, reapplies `30_analytics_grants.sql`, and runs `ANALYZE`.
- **Naming/layout:** project `themisQL`, Compose project `themisql`; workspace `themisql-workspace`; distributions/packages `themis-api`/`themis_api`, `themis-core`/`themis_core`, `themis-seed`/`themis_seed`. `compose.yaml` is at repo root (not `infra/`). Host ports: API 8000, target DB 5433, app DB 5434; bound to 127.0.0.1. `.env.example` has local-only defaults and Compose boots without `.env`.
- **Images/services:** target `postgres:16.16-bookworm`; app `pgvector/pgvector:0.8.7-pg16-bookworm`; app-db initializer only enables `vector` (no app tables/migrations yet). API exposes `/healthz` (liveness), `/readyz` (SELECT 1 against both DBs with short timeouts) and the M1 Part B `POST /ask`; without LLM env, `/ask` returns a structured 503. Seed uses a pinned deterministic generator; no binary `pg_dump` is committed.
- **M1 Part B executor/prompt boundary (superseded by M2 Steps 1–9):** the M1 executor originally accepted raw SQL and used `autocommit=True` plus explicit `BEGIN READ ONLY`, the single-source `SET LOCAL statement_timeout`, `fetchmany(max_rows + 1)` (default cap 200 for `/ask`), and always rolled back. M2 now requires `ValidatedSQL` from the AST guardrail engine before execution and adds an app-side cancellation watchdog. Prompts remain advisory and full-DDL-only for C0; schema introspection reads catalog metadata through the same `ask_readonly` role.
- **M2 guardrail decisions:** `sqlglot` is the primary Postgres parser/rewriter and `pglast` cross-checks statement count/type before policy; the final AST-serialized SQL is re-parsed by **both** sqlglot and pglast. Relation policy allows only curated `analytics` views and is CTE-aware; unqualified relations must resolve to that allowlist. Static column qualification is advisory when a construct cannot be resolved, but unknown identifiers on known sources fail fast. The engine serializes only from the rewritten AST, injects/clamps outermost LIMIT, wraps set operations in a subselect, and records checks/rewrites in `GuardrailReport`. Policy rejections are terminal `rejected_unsafe` results (HTTP 200 structured response from `/ask`) with error code/message and report, not raw executor errors. The committed corpus is a curated labeled suite, while Hypothesis covers arbitrary/injected input; the DB privilege model remains the final backstop.
- **M3 Steps 1–4 decisions:** the FSM is hand-written with an explicit transition table; terminal states have no outgoing edges. The repair budget counts **three total generations**, not three repairs, and the default wall-clock cap is **60 seconds** pending the API setting in Step 6. `POLICY_HARD` is terminal `REJECTED_UNSAFE` with a security event; repeated `POLICY_SCOPE` is `REJECTED_UNSAFE`; duplicate ASTs and exhausted budgets are `FAILED_UNREPAIRABLE`. `EMPTY_RESULT` is not an error and will map to `DONE_WITH_WARNINGS` when Step 5 lands. Audit rows are append-only: request metadata, events, attempts and outcome are separate inserts, with terminal state in `audit.outcomes` rather than an update to `audit.requests`. Replay never calls the LLM; it revalidates and re-executes the last recorded validated SQL and reports schema-fingerprint drift. `audit.attempts` already carries nullable `prompt_tokens`/`completion_tokens` so later token-usage work needs no schema alteration.
- **Seed v0 preset:** only `small`, seed `20240101`, fixed 2024-01-01..2024-12-31 local window, timezone `America/New_York`, 50k orders, 18k customers, 160 products, 12 categories, 6k subscriptions. Ten tables/views: `categories`, `products`, `customers`, `orders`, `order_items`, `refunds`, `plans`, `subscriptions`, `subscription_events`, `shipments`.
- **Traps included and visible:** integer-cent money; legacy status codes (`orders.stat_cd` P/S/C/X, revenue only C/S; `subscriptions.stat_cd` A/P/C); `is_test` accounts remain visible in views and must be filtered (352 visible test customers, 921 visible test orders); soft-deleted customers and all dependent rows hidden from views (562 raw deleted customers, 4036 hidden orders; curated orders 45964); partial/multiple refunds (571 curated multi-refund items; refund cap is enforced by generator/unit test, not a cross-row DB constraint); UTC vs local date mismatch (18866 curated orders); deprecated `revenue_old_cents` exposed with comments but wrong; PII (email/name) exists only in raw `warehouse`, excluded from `analytics`.
- **Deferred to seed v1:** merged customers (`merged_into`), multi-currency, promo codes, inventory, marketing/web events (large table), distractor tables, large preset and committed `pg_dump`.
- **Determinism:** Faker 40.69.0 and NumPy 2.5.5 are pinned by `uv.lock`; `seed/tests/test_generator.py` asserts a committed SHA-256 digest, so the determinism test depends on the lock. `tzdata` is pinned for timezone stability. Changing those libraries requires reviewing the digest and golden aggregates.
- **Test layout:** test dirs intentionally have no `__init__.py` (avoids duplicate `tests` package for mypy/pytest). Root pytest `pythonpath = ["tests/integration"]`; integration helper is `tests/integration/integration_support.py`. Temporary local validation used an ad-hoc fixture, not committed.
- **LLM provider revision (supersedes the plan's Claude default):** the app uses an OpenAI-compatible chat-completions provider via plain `httpx`; Gemini's free tier through Google AI Studio's OpenAI-compatible endpoint is the default target. Required env vars are `LLM_BASE_URL`, `LLM_API_KEY` and `LLM_MODEL` (no hard-coded defaults); `LLM_MIN_INTERVAL_SECONDS` optionally spaces calls. The live C0 baseline verified the documented base URL and `gemini-3.1-flash-lite` against Google's endpoint on 2026-12-15, including JSON-schema `response_format` with `strict: true`; `gemini-2.5-flash` remains an alternative, not a hard requirement. Requests use temperature 0, one reformat retry on invalid output (`LLMInvalidOutputError`), retries on 429/5xx with exponential backoff honoring `Retry-After` (`LLMHTTPError`), and a cache key containing the model and base URL host. The `anthropic` dependency was removed from `uv.lock`.
- **M1 Part A comparator rule:** ints and integral `Decimal`s compare exactly; other numeric (`float`/non-integral `Decimal`) compare with inclusive relative tolerance `abs(a-b) <= tol * max(abs(a),abs(b))`, default `1e-6`, overridable per case. Booleans never match numbers; strings strip trailing whitespace only; date, naive timestamp and tz-aware timestamp are distinct kinds (aware compared as UTC instants). Columns match by value signature with injective mapping (joint row verification handles duplicate signatures); rows are multisets unless `order_sensitive`.
- **M1 Part B eval decisions:** gold validation uses two independent read-only executions and requires a strict match; it does not accept a truncated result. The baseline reuses the production `run_c0` path (not a fork) and compares predicted versus every gold SQL for a case (any match wins). Valid-SQL rate counts cases with a non-null predicted SQL and no recorded error, regardless of correctness. Latency percentiles use nearest-rank on the per-case total pipeline latency. The report provenance header intentionally omits a wall-clock timestamp so identical cached runs produce identical Markdown.

## 3. How to run everything

Prerequisites: Docker Engine + Compose v2, `uv`, Python 3.12 (uv can provision it). Run from repo root.

```bash
uv sync --all-packages                 # local dev/unit environment
uv run pre-commit install              # optional local hooks
docker compose up --build              # target-db + app-db + seed + api
docker compose ps                      # target-db/app-db/api healthy; seed exited 0
docker compose logs seed               # prints seed summary, no secrets
curl http://127.0.0.1:8000/healthz
curl http://127.0.0.1:8000/readyz

# C0 /ask requires LLM_BASE_URL, LLM_API_KEY and LLM_MODEL in .env or the shell.
# Without them the API still starts and /ask returns a structured 503.
curl -fsS -X POST http://127.0.0.1:8000/ask \
  -H 'content-type: application/json' \
  -d '{"question":"How many products are in the catalog?"}'

# Bare CLI: remote /ask, or in-process C0 with --local (needs DB + LLM env).
uv run themis-ask "How many products are in the catalog?"
uv run themis-ask --local "How many products are in the catalog?"

# Eval: export the local .env, then point at the host-reachable read-only role.
set -a; . ./.env; set +a
export TARGET_DATABASE_URL="postgresql://ask_readonly:${ASK_READONLY_PASSWORD}@127.0.0.1:${TARGET_DB_PORT:-5433}/themis_target"
uv run themis-eval validate --cases eval/cases/m1_draft.yaml --write
uv run themis-eval baseline --cases eval/cases/m1_draft.yaml --split dev \
  --markdown eval/reports/c0_baseline.md --jsonl eval/reports/c0_baseline.jsonl

docker compose exec target-db psql -U ask_readonly -d themis_target \
  -c "select count(*) from analytics.orders"   # 45964
```

Reset the stack (and re-run first-time DB bootstrap): `docker compose down -v`.
Custom passwords/ports: copy `.env.example` to `.env`; URLs must URL-encode special characters if changed.
`POST /ask` caps rows at `ASK_MAX_ROWS` (default 200) and reports truncation. It is local-only in M1 because the AST guardrail does not exist until M2; do not expose it beyond localhost. LLM responses are cached in the `themis_llm_cache` volume.

Manual seed against a host-reachable target DB as owner/admin (not `ask_readonly`):

```bash
TARGET_DATABASE_URL='postgresql://themis_admin:themis_local_admin@127.0.0.1:5433/themis_target' \
  uv run python -m themis_seed --preset small
# Override grants file with THEMIS_ANALYTICS_GRANTS_SQL if not running from repo root.
```

Checks:

```bash
uv run ruff format --check .
uv run ruff check .
uv run mypy
uv run pytest -m "not integration"       # unit tests, no Docker
uv run pytest -m integration             # testcontainers; needs Docker daemon
```

CI (`.github/workflows/ci.yml`) runs the same quality commands in `quality` and the integration suite in `integration` on `ubuntu-latest`. Local `uv run uvicorn themis_api.main:app --port 8000` needs `TARGET_DATABASE_URL` and `APP_DATABASE_URL` in the environment.

## 4. Known gaps and risks (not fixed)

- Compose boot, Dockerfiles and the testcontainers fixture are now verified on this machine. **GitHub Actions CI has not been re-run** since the M1 Part B / M2 changes.
- DB-side security: role GUC defaults can be reset by any session that can run arbitrary SQL; catalog reads remain possible for the role. The hardened executor now requires `ValidatedSQL`, runs explicit `BEGIN READ ONLY`, `SET LOCAL statement_timeout`, `fetchmany(max_rows + 1)`, unconditional `ROLLBACK`, and has an app-side cancellation watchdog. The guardrail engine rejects `SET`/stacked/catalog SQL, rewrites LIMIT and serializes from AST; the 216-case corpus, Hypothesis fuzzing and PostgreSQL 16 sandbox tests now cover M2 Steps 6–8. The corpus and fuzzing cannot prove absence of parser differentials, so keep the DB privilege boundary authoritative.
- `/readyz` is only a bounded `SELECT 1`; no connection pooling, auth or rate limiting yet. The audit schema/store/replay primitives exist, but M3 Steps 5–7 still need the unified orchestrator, API SSE/audit endpoints and startup lifespan wiring. TestClient emits a non-failing Starlette/httpx deprecation warning in this environment.
- Seed v0 does not include the v1 traps listed above. Refund caps are not enforced by a DB constraint. 18,866 of 45,964 curated orders (41%) differ between UTC date and local date because evening hours are weighted heavily; this is documented, not a bug, but adjust generator + golden if a lower rate is wanted.
- Golden values/digest depend on pinned Faker/NumPy/tzdata behavior; lock upgrades need explicit review. Bootstrap is not idempotent on a reused volume.
- CI actions use major-version tags (not SHA-pinned), and the testcontainer helper uses generic `DockerContainer` plus `exec` to run `bootstrap.sh`; verify the fixture on a real Docker host.
- **M1 and M2 are committed** (`3219a83`, `363f724`, `d1bce34`, `7655da5`, `2c474e2`); **M3 Steps 1–4 are uncommitted.** All 12 draft cases are `validated`; `themis_eval` still uses the existing C0 runner until Step 5. `sqlglot==30.40.0`/`pglast==8.9` and dev-only `hypothesis==6.177.0` are locked without changing Faker/NumPy/tzdata pins. `uv.lock` is unchanged by M3 Steps 1–4.
- **Live LLM status:** the cached C0 baseline did call the configured Gemini endpoint successfully and Google accepted JSON-schema `response_format`; this is no longer an unverified integration. However, the baseline is a single temperature-0 run over 12 dev cases with no confidence intervals, and the two mismatches show the model's over-filtering behavior (`is_test = false` added when the question did not ask for it). `LLMResponse` has no token-usage fields, so eval token/cost fields remain `None`. Provider error bodies are not echoed by `LLMHTTPError`; a future schema/HTTP 400 rejection would need a targeted probe to capture the exact provider payload.
- The C0 baseline report uses the local LLM cache (`~/.cache/themisql/llm` by default; 12 entries after the run); reruns with the same prompts/model/host should be cache hits. Do not commit provider credentials or cache contents.

## 5. Next steps

1. **Review and commit checkpoint for M3 Steps 1–7:** inspect all files listed above; rerun the checks above.
2. **M4 (next milestone):** schema pruning, glossary integration, cost-gate EXPLAIN rules, and UI/presenter grounding.
3. **Later eval work:** extend `LLMResponse` with token usage (the audit schema already has nullable token columns), add confidence intervals / repeated runs, and measure repair/C3 lift when the unified orchestrator is live. The current C0 number (83.3% strict/lenient, 100% valid SQL) is the baseline to beat.

---

### M5 Metric Glossary and Conformance (Steps 1–5 delivered locally, uncommitted)

- **Semantic Catalog (`semantic/` + typed loader/resolver in `themis_core`):**
  - Created versioned YAML catalogs under `semantic/`:
    - `semantic/glossary.yaml` — **7 certified metrics** (`revenue`, `net_revenue`, `active_customers`, `aov`, `refund_rate`, `delivered_orders`, `active_subscriptions`), **6 dimensions** (`channel`, `country`, `category`, `month`, `plan`, `department`) and global time/fiscal-year rules. Metric fields use the implemented schema: `description`, `grain`, `expression`, `requires` (`tables`/`joins`), `canonical_filters`, `time_column`, `allowed_dimensions`, `caveats`, `ambiguity` and per-metric examples.
    - `semantic/tables.yaml` — **10 curated `analytics` views** with `columns`, `join_keys`, `grain`, descriptions, PII columns and default exclusions.
    - `semantic/examples.yaml` — **10 NL-to-SQL few-shot examples** matched to metrics/entities and strictly disjoint from `eval/cases/`.
  - `themis_core.semantic.loader` validates all three catalogs with Pydantic models; `themis_core.semantic.resolver` deterministically resolves question terms/aliases to metrics/entities, surfaces ambiguity for conflicting definitions, and returns structured `MetricBindings` (expressions, canonical filters, required joins, default exclusions, allowed dimensions and top-k examples).
  - Catalog content was aligned to the actual seeded `analytics` columns: `customers.acquisition_channel`, `orders.order_ts_utc`, `subscriptions.started_on`; the dimension name `segment` was replaced by `department` (`categories.department`), and example SQL uses `c.channel` only as a projected alias. `TableView` now carries a required `columns: list[str]` list populated for all 10 views.
  - Two examples that exactly duplicated eval gold SQL (`ex_products_by_department`, `ex_shipping_cost_by_carrier`) were rewritten to keep all 10 examples while making normalized SQL distinct from `eval/cases/`.

- **Prompt Injection & Post-Generation AST Conformance (`themis_core` / `themis_llm`):**
  - Added `GlossaryAwareContextBuilder` stage hook (`themis_core.orchestration.stages`) that resolves the question to metric bindings, injects metric definitions, required filters/default exclusions and top-k few-shot examples into pruned DDL when `PipelineConfig.glossary` is enabled. `run_pipeline` now accepts `app_database_url` and automatically selects `GlossaryAwareContextBuilder` for glossary configs and `PrunedContextBuilder` for pruned-only configs when a URL is supplied; without a URL it falls back to full DDL so existing fixtures remain compatible.
  - Implemented deterministic **AST conformance checking** (`themis_core.semantic.conformance`) using `sqlglot` to verify bound metric rules (canonical/required filters, default exclusions, allowed dimensions and referenced view/column existence against the schema snapshot).
  - Conformance violations emit a structured `Failure` classified as `FailureClass.POLICY_SCOPE`, giving the M3 bounded repair loop its single corrective attempt. The orchestrator runs guardrail validation and conformance inside the single `VALIDATE` state entered once per generation attempt: a repairable `POLICY_SCOPE` transitions to `GENERATE` for the next attempt, while a passing SQL transitions to `COST_CHECK`. The repair feedback path uses the actual `conformance_failure` (fixing a stale-variable path when conformance failed).

- **CI Semantic Linter (`themis_core.semantic.linter` + CLI):**
  - Added `core/src/themis_core/semantic/linter.py` with public `lint_semantic(...)` (aliases `lint_catalogs`, `lint_catalog`), `LintReport` (`ok`/`passed`/`is_valid`/`valid`, `errors`, `warnings`), `LintIssue`, `LintSeverity` and `SemanticLintError`. It validates Pydantic schemas, parses all metric expressions, filters, exclusions, joins, dimension references and example SQL with sqlglot's PostgreSQL dialect, checks references against `semantic/tables.yaml` and optionally a `SchemaSnapshot` or `--db-url`, and rejects question or normalized-SQL overlap with `eval/cases/*.yaml`.
  - CLI: `uv run python -m themis_core.semantic.linter [--semantic-dir DIR] [--glossary FILE] [--tables FILE] [--examples FILE] [--eval-cases-dir DIR] [--db-url DSN] [--check-db]`. `--check-db` reads `TARGET_DATABASE_URL`; exit status is 0 on clean lint and 1 on errors.

- **Tests & `C2` Benchmark Support (`themis_eval`):**
  - Added unit tests `core/tests/test_semantic_linter.py` (including stale-column, unknown-view, parse-error and benchmark-overlap failure cases) alongside loader/resolver/conformance unit tests (**56 semantic unit tests passing**).
  - Added `tests/integration/test_semantic_conformance_c2.py`: verify linting against the real seeded `analytics` snapshot and via `--db-url`, and exercise a glossary/C2 glossary-binding violation caught and repaired via `POLICY_SCOPE` on attempt 2 using fake LLM responses. Both tests are marked `integration`.
  - Added non-Docker unit test `test_c2_conformance_violation_repairs_with_single_validate_per_attempt` in `core/tests/test_orchestrator.py`: it injects a C2 (`glossary=True, repair=True`) metric-binding context, catches a conformance violation on attempt 1, repairs on attempt 2, and asserts one `VALIDATE` transition per attempt with no duplicate `validate -> validate` transition.
  - Added `C2_CONFIG` (pruned schema + glossary enabled, single shot) to `themis_core.config`; `themis_eval` CLI accepts `--config c0|c1|c2`, and baseline/report config labels distinguish C0/C1/C2. `eval/src/themis_eval/baseline.py` passes `app_database_url` through to the pipeline for pruned/glossary configs.

- **Decisions:**
  - Semantic catalog uses the actual seeded schema names rather than introducing adapter aliases; the linter checks both `tables.yaml` and optional live schema snapshots so drift fails CI.
  - Examples are benchmark-disjoint by question and normalized SQL; duplicate normalized SQL is treated as leakage/overlap.
  - Glossary conformance repairs are `POLICY_SCOPE` (one corrective attempt), preserving M3 repair-budget semantics; C2 itself remains single-shot unless `repair=True` is configured.
  - `test_orchestrator_audit.py` now carries the module-level `integration` marker so `pytest -m "not integration"` is a clean no-Docker gate.

- **Checks that passed locally (M5 Steps 1–5):**
  - `uv run python -m themis_core.semantic.linter` — **passed: 3 catalogs, 10 examples, 12 eval cases checked**.
  - `uv run ruff format --check .` — **136 files already formatted**.
  - `uv run ruff check .` — **All checks passed**.
  - `uv run mypy` — **no issues in 123 source files**.
  - `uv run pytest core/tests/test_orchestrator.py -v` — **16 passed** (includes C2 conformance repair with one `VALIDATE` per attempt).
  - `uv run pytest -m "not integration" -q` — **646 passed, 49 deselected** (includes 56 semantic unit tests).
  - `uv run pytest seed/tests/test_generator.py -q` — **5 passed**.
  - `uv run pytest core/tests/test_semantic_loader.py core/tests/test_semantic_resolver.py core/tests/test_semantic_conformance.py core/tests/test_semantic_linter.py -q` — **56 passed**.
  - Integration suite: **49 tests collected/deselected**. The latest local environment could not start Docker (`/var/run/docker.sock` unavailable); a Docker-host run reported **48/49 passed** with the C2 repair test failing on `InvalidTransitionError: invalid transition: validate -> validate`. That duplicate `VALIDATE` transition is now fixed and covered by the new non-Docker orchestrator unit test; rerun `uv run pytest -m integration -q` on a Docker host to confirm 49/49.
  - `uv.lock` unchanged; no third-party dependency was added for M5.

---

### M6 Cost & Latency Gate (Steps 1–6 delivered locally, uncommitted)

- **Step 1 — plan parser (`core/src/themis_core/cost/plan.py`, `cost/__init__.py`):**
  - Added `ExplainSummary` plus `SeqScanFinding`, `NestedLoopFinding`, `SortHashFinding` and recursive `parse_explain_json` (accepts psycopg-decoded JSON lists, raw JSON text and single-row wrappers).
  - Extracts root `Total Cost`/`Plan Rows`, max `Plan Rows`, max scan rows, sequential scans (relation, rows, cost, filter presence), nested loops (outer/inner rows, join filter, inner-subtree predicate, row product), Cartesian joins, all `Sort`/`Hash` nodes with cost/rows, node count and deterministic SHA-256 plan digest. `to_dict()` is JSON-serializable for audit persistence.
  - **Cartesian-join rule:** a `Nested Loop` is flagged only when it has no `Join Filter`, its inner subtree has no `Index Cond` / `Recheck Cond` / `Filter` predicate, and `outer_rows * inner_rows > 10_000` (strict). Indexed joins with a parameterized inner `Index Cond` are explicitly covered by a unit test and are **not** flagged.
- **Step 2 — read-only explainer, rules and gate stage (`cost/explain.py`, `cost/rules.py`, `cost/gate.py`):**
  - `explain_validated_readonly` accepts only guardrail-minted `ValidatedSQL` (raw strings raise `TypeError`), executes exactly `BEGIN READ ONLY`, `SET LOCAL statement_timeout = '<timeout>'`, and `EXPLAIN (FORMAT JSON) <validated.sql>` (never `ANALYZE`), reads the plan, and unconditionally rolls back/closes in `finally`. Database failures become sanitized `ExplainError`.
  - `CostThresholds` exposes `max_total_cost` (default `1_000_000`), `max_estimated_rows` (default `100_000`), `max_seq_scan_rows` (default `10_000`), `yellow_cost_ratio` (`0.5`) and `expensive_node_cost` (`1_000`), all validated. `classify_plan` returns a deterministic Green/Yellow/Red verdict with structured warnings (`cost_yellow_*` / `cost_warning_*`) and optimization hints. `CostVerdict.AMBER` remains an alias of `YELLOW`.
  - `CostGateStage` implements the stage hook, stores the explain summary/digest/estimated rows, and degrades EXPLAIN failures to a Yellow `cost_explain_unavailable` warning so the executor timeout stays the backstop.
- **Step 3 — orchestrator, config and audit persistence:**
  - `orchestration/stages.py`: cost hook now receives `ValidatedSQL`; `CostAssessment` carries `warnings`, `hints` and `explain_summary` (verdict enum re-exported from `cost.rules`).
  - `orchestration/orchestrator.py`: when `config.cost_gate` is enabled and no hook is injected, the orchestrator constructs `CostGateStage` with the loaded statement timeout. Every validated attempt enters `COST_CHECK` exactly once. Green/Yellow proceed to `EXECUTE`; Yellow warnings flow through presentation into `warnings` and terminal `DONE_WITH_WARNINGS`. Red creates `FailureClass.COST_RED` with deterministic hints; with `config.repair` and budget remaining it routes back to `GENERATE` with a repair prompt, otherwise it terminates in `REJECTED_COST` (`error_code="cost_red"`) with diagnostics and the `ExplainSummary`.
  - `config.py`: `cost_gate=True` is supported; added `PipelineConfig.c3()` / `C3_CONFIG` = pruned schema + glossary + bounded repair + cost gate. C0/C0_REPAIR/C1/C2 keep the cost gate off. This C3 composition is the confirmed project deviation from the plan's ablation table (where the cost gate was C4).
  - Audit persistence: `AttemptRecord` and `AuditOutcomeRecord` carry optional `explain_summary` dicts, `PostgresAuditStore` inserts/reads them as JSONB, `PipelineResult` exposes `explain_summary`, and new idempotent migration `infra/app-db/migrations/003_cost_summary.sql` adds `explain_summary jsonb` to `audit.attempts` and `audit.outcomes` and records version `003_cost_summary` in `public.schema_migrations` (matching 001/002 conventions; API startup migrator picks it up automatically).
  - Tests added/updated: `core/tests/test_cost_plan.py` (16 tests), `core/tests/test_cost_rules.py`, `core/tests/test_cost_explain.py`, `core/tests/test_cost_gate_stage.py`, plus cost-gate orchestrator tests (Red repair with hints and single `COST_CHECK` per attempt, Red without repair → `REJECTED_COST`, Red with exhausted budget → `REJECTED_COST`, Yellow → `DONE_WITH_WARNINGS`) and audit-record summary preservation.
- **Checks that passed locally (M6 Steps 1–3):**
  - `uv run pytest core/tests/test_cost_plan.py core/tests/test_cost_explain.py core/tests/test_cost_rules.py core/tests/test_cost_gate_stage.py core/tests/test_config.py core/tests/test_stages.py core/tests/test_orchestrator.py core/tests/test_audit_store.py -q` — **86 passed**.
  - `uv run pytest -m "not integration" -q` — **695 passed, 49 deselected**.
  - `uv run ruff format --check .` — **145 files already formatted**.
  - `uv run ruff check .` — **All checks passed**.
  - `uv run mypy` — **no issues in 132 source files**.
  - `uv.lock` unchanged; no third-party dependency added.

- **Step 4 — C3 eval support (`themis_eval`):**
  - `eval/src/themis_eval/cli.py`: `--config c3` selects `C3_CONFIG` (pruned schema + glossary + bounded repair + cost gate), requires `--app-database-url` or `APP_DATABASE_URL` consistently with `c1`/`c2`, and forwards it to `run_baseline`; `eval/src/themis_eval/baseline.py` adds the `C3 (pruned, glossary=on, repair=on, cost_gate=on)` label and keeps the same pruned-mode drift checks and recall@k path as C1/C2.
  - Added `eval/tests/test_eval_cli.py` (config selection for c0/c1/c2/c3, `APP_DATABASE_URL` requirement/fallback, c0 unaffected) and a C3 label/report-provenance test in `eval/tests/test_baseline.py`. Note: test module basenames are unique (`test_eval_cli.py`, `test_cost_gate_stage.py`) because the repo uses pytest's default import-prepend mode.
- **Step 5 — real PostgreSQL integration tests (`tests/integration/test_cost_gate.py`):**
  - `test_explain_is_read_only_non_analyze_and_does_not_execute_query`: runs `explain_validated_readonly` as `ask_readonly` on an unconstrained cross join under a 3s timeout; confirms a plan is returned (a real execution hits the timeout), confirms `ask_readonly` still gets `InsufficientPrivilege` on a write, and compares row counts before/after.
  - `test_expensive_query_is_red_and_rejected_cost_when_repair_disabled`: real orchestrator + cost gate against target/app DBs; expensive query is classified Red, terminates in `REJECTED_COST` with `error_code="cost_red"` and hints, and persists `explain_summary` as JSONB on `audit.attempts` and `audit.outcomes`; also verifies migration `003_cost_summary` and JSONB column types.
  - `test_c3_repairs_cost_red_and_persists_explain_summaries`: builds the schema index and runs C3 through `run_pipeline` and audited `run_orchestrated` with a deterministic fake LLM; attempt 1 is `COST_RED` with optimization hints in the repair prompt, attempt 2 is a selective query that passes `COST_CHECK` and succeeds; both attempts' `explain_summary` JSONB and the outcome's summary are read back via `PostgresAuditStore`. Exactly one `COST_CHECK` transition per attempt (`[1, 2]`).
  - Updated the pre-existing `tests/integration/test_schema_index_pruning.py` snapshot-count assertion from `== 1` to `>= 1` because the shared session-scoped `app_db` now legitimately accumulates snapshots from C2 and C3 tests running before it.
- **Step 6 — final docs and quality gate:**
  - Updated `README.md`, `core/README.md`, `eval/README.md` and this file with M6 module layout, default thresholds, `003_cost_summary.sql`, `--config c3`, confirmed deviations and final test counts.
  - **Confirmed deviation 1:** `C3_CONFIG` combines `PRUNED` schema + glossary + bounded repair + cost gate (the plan's ablation table put the cost gate in C4).
  - **Confirmed deviation 2:** Yellow plans execute normally with structured warnings propagated to `warnings`/`DONE_WITH_WARNINGS`; no reduced timeout is applied for Yellow.
  - **Final checks that passed locally (M6 Steps 1–6):**
    - `uv run pytest seed/tests/test_generator.py -q` — **5 passed**.
    - `uv run pytest -m "not integration" -q` — **703 passed, 52 deselected**.
    - `uv run pytest -m integration -q` — **52 passed, 703 deselected** against real PostgreSQL 16 testcontainers (Docker socket available).
    - `uv run ruff format --check .` — **147 files already formatted**.
    - `uv run ruff check .` — **All checks passed**.
    - `uv run mypy` — **no issues in 134 source files**.
    - `git diff --stat -- uv.lock` — empty; no state-changing git commands run and no third-party dependency added.

## 5. Next steps

1. **Review and commit checkpoint for M6 Steps 4–6:** inspect `eval/src/themis_eval/{cli,baseline}.py`, `eval/tests/test_eval_cli.py`, `eval/tests/test_baseline.py`, `tests/integration/test_cost_gate.py`, the shared-`app_db` assertion change in `tests/integration/test_schema_index_pruning.py`, and the updated docs; rerun the quality gate above.
2. **M7 (in progress):** Steps 1–3 below are delivered locally (presenter grounding, answer payload persistence, typed API contracts). Steps 4–5 (Next.js workspace/results/provenance UI) and Step 6 (final end-to-end integration/docs gate) remain.

---

### M7 Presenter Grounding, Web Frontend and Final Evaluation — Steps 1–3 delivered locally (uncommitted)

- **Step 1 — deterministic grounded presenter (`core/src/themis_core/presenter/`):**
  - Added `models.py` (`GroundingIssue`, `GroundingReport`), `grounding.py` (`build_summary`, `verify_grounding`), `grounded.py` (`GroundedPresenter`) and `provenance.py` (`metric_bindings_to_dict`, `build_clarification`, `build_answer_payload`, config preset labels, JSON-safe cell encoding).
  - Summaries are rendered directly from returned rows/columns (single-row assignments, multi-row row/column counts with truncation marker, zero-row notice). `verify_grounding` checks every numeric claim against returned cells, row count and column count after normalizing currency symbols, thousands separators, percentages (`12.5%` ↔ `0.125`/`12.5`) and standard 0–2 decimal rounding; backticked entities must match returned columns/cells or supplied provenance entities. Any ungrounded claim rejects the whole summary, appends the structured `summary_grounding_failed` warning and preserves the structured issue report for the UI.
  - `GroundedPresenter` is now the default presenter in `run_orchestrated`; `PresentationInput`/`Presentation`/`PipelineResult` carry `row_count`, `summary`, `grounding`, `metric_bindings`, `clarification` and `answer_payload`. Safe degradation on presenter errors remains table-only.
- **Step 2 — append-only answer payload persistence:**
  - Added idempotent migration `infra/app-db/migrations/004_answer_payload.sql` (`audit.outcomes.answer_payload jsonb`, version `004_answer_payload`). Because existing outcome/attempt rows are protected by `SQLSTATE 55000` triggers, the payload is written only as part of the single terminal `INSERT` in `PostgresAuditStore.finish_request`; no `UPDATE` path was added.
  - `AuditOutcomeRecord` and `PostgresAuditStore.get` read/write `answer_payload`; legacy rows with `answer_payload IS NULL` are handled gracefully in `GET /ask/{id}`.
  - `build_answer_payload` packages `validated_sql`, `tables_used`, `metric_bindings`, `assumptions`, `warnings`, `explain_summary`, `attempts_used`, `audit_id`, `replay_endpoint`, rows/columns/summary/grounding/clarification and config label.
- **Step 3 — unified typed API contracts, endpoints and CORS:**
  - Added `apps/api/src/themis_api/serialization.py` plus typed Pydantic grounding/metric/ambiguity/example/clarification models in `ask.py`; `ASK` request accepts optional case-insensitive `config` in `c0`–`c3` while preserving the legacy repair-capable C0 default when omitted.
  - Added `GET /ask/{id}` (typed persisted payload with legacy-null fallback, 404/409 handling) and `POST /ask/{id}/replay` (one-click replay without LLM, re-runs guardrail+executor and re-grounds the replayed rows with `summary`/`grounding`/`warnings`; `/audit/{id}/replay` shares the same helper and now also accepts an empty body). Fixed replay timeout parsing to use `load_statement_timeout`.
  - Extended `Provenance` with full grounding/provenance metadata and made `POST /ask`, `POST /ask/stream`, persisted `GET /ask/{id}/events` (now emits a terminal typed `result` frame), and replay responses shape-compatible for the web UI.
  - Added CORS middleware for `http://localhost:3000` and `http://127.0.0.1:3000` with `CORS_ORIGINS` override (documented in `.env.example`, `README.md`, and `apps/api/README.md`).
  - Tests: added `core/tests/test_presenter_grounding.py` (grounded summary, format/percent/rounding normalization, ungrounded number/entity rejection, tamper-drop fallback, provenance payload match); extended `core/tests/test_orchestrator.py` for grounded summary + persisted answer payload; extended `apps/api/tests/test_ask.py` for `C0`–`C2` selection, CORS, persisted/legacy `GET /ask/{id}`, 404 and full SSE result payload.
- **Verification for Steps 1–3 (local):**
  - `uv run pytest core/tests/test_presenter_grounding.py core/tests/test_orchestrator.py core/tests/test_stages.py core/tests/test_pipeline.py core/tests/test_audit_store.py apps/api/tests -q` — **66 passed** (before full suite; includes all targeted files).
  - `uv run pytest -m "not integration" -q` — **717 passed, 52 deselected** (only the pre-existing Starlette/httpx deprecation warning).
  - `uv run pytest tests/integration/test_audit_persistence_replay.py tests/integration/test_orchestrator_audit.py -q` — **18 passed** against real PostgreSQL 16 testcontainers, confirming migration `004_answer_payload` and append-only audit/replay compatibility.
  - `uv run ruff format --check .` — **154 files already formatted**.
  - `uv run ruff check .` — **All checks passed**.
  - `uv run mypy` — **no issues found in 141 source files**.
  - `uv.lock` unchanged; no third-party dependency added and no state-changing git commands run.
- **Remaining M7 work:** Step 4/5 Next.js App Router frontend under `apps/web` (ask workspace, live SSE timeline, results/export, provenance drawer, replay, clarification/unsafe/cost states), then Step 6 end-to-end API+presenter integration test under `tests/integration/`, frontend build/type checks, `apps/web/README.md` and final docs/quality gate.

---

### M7 Presenter Grounding, Web Frontend and Final Evaluation — Steps 4–6 delivered locally (uncommitted)

- **Step 4 — Next.js App Router frontend (`apps/web/`):**
  - Added `apps/web` with Next.js 16 (App Router), TypeScript strict, Tailwind CSS and minimal dependencies. Pages: `/` (ask workspace) with live SSE pipeline timeline, results table, provenance drawer (validated SQL, metric bindings, explain summary, attempts/events), and one-click "Replay Without LLM" button. State handling for `answered`, `needs_clarification`, `rejected_unsafe`, `rejected_cost`, `out_of_scope` and `error` terminal states.
  - Components: `AskWorkspace`, `PipelineTimeline` (live `transition` frames → stage cards), `ResultsTable`, `ProvenanceDrawer`, `ReplayButton`, `ClarificationChips`, `ErrorBanner`. SSE client in `lib/sse.ts` parses `transition`/`result`/`error` frames, normalizes lowercase `RunState` values from the API (`received`, `triage`, `context_build`, `generate`, `validate`, `cost_check`, `execute`, `present`, `done`, `done_with_warnings`, `needs_clarification`, `out_of_scope`, `rejected_unsafe`, `rejected_cost`, `failed_unrepairable`).
  - API client in `lib/api.ts` with `streamAsk`, `getAsk`, `replayAsk`, `postAsk`; `NEXT_PUBLIC_API_BASE_URL` defaults to `http://localhost:8000`.
  - CORS pre-configured in API for `http://localhost:3000`/`http://127.0.0.1:3000`.

- **Step 5 — end-to-end API + presenter integration test (`tests/integration/test_presenter_api_e2e.py`):**
  - `test_ask_get_persists_grounded_payload_and_replay_skips_llm`: full C2 run (pruned schema + glossary) with deterministic fake LLM returning net revenue SQL; asserts grounded summary contains `net_revenue`, `grounding.passed=true`, `provenance.config="C2"`, `provenance.metric_bindings.metrics[0].id="net_revenue"`, persisted `answer_payload` JSONB round-trip via `GET /ask/{id}`, and one-click replay re-executes without LLM (`llm.calls` unchanged).
  - `test_ask_stream_sse_emits_transitions_typed_result_and_persisted_get`: C2 SSE run; asserts SSE `transition` frames emit the exact state sequence (`received` → `triage` → `context_build` → `generate` → `validate` → `cost_check` → `execute` → `present` → `done`), terminal `result` frame matches the typed `AskResponse` contract, persisted `GET /ask/{id}` reconstructs the same payload, and replay works.

- **Step 6 — final docs and complete quality gate:**
  - Updated `README.md`, `apps/api/README.md`, `apps/web/README.md`, `core/README.md` and this file with M7 deliverables, setup/run commands for `apps/web` + `apps/api`, `C0`–`C3` config selector details, and final test counts.
  - **Final checks that passed locally (M7 complete):**
    - `uv run pytest seed/tests/test_generator.py -q` — **5 passed**.
    - `uv run python -m themis_core.semantic.linter` — **passed: 3 catalogs, 10 examples, 12 eval cases checked**.
    - `uv run ruff format --check .` — **155 files already formatted**.
    - `uv run ruff check .` — **All checks passed**.
    - `uv run mypy` — **no issues in 142 source files**.
    - `uv run pytest -m "not integration" -q` — **717 passed, 54 deselected**.
    - `npm --prefix apps/web run typecheck` — **passed**.
    - `npm --prefix apps/web run build` — **passed** (Next.js 16 Turbopack production build).
    - `uv run pytest -m integration -q` — **54 passed, 717 deselected** against real PostgreSQL 16 testcontainers (Docker socket available).
    - `git diff --stat -- uv.lock` — empty; no state-changing git commands run and no third-party dependency added.

## 5. Next steps

1. **Review and commit checkpoint for M7:** inspect all files listed above; rerun the quality gate above.
2. **Optional future work:** extend `LLMResponse` with token usage (audit schema already has nullable token columns), add confidence intervals / repeated runs to eval, and measure repair/C3 lift when the unified orchestrator is live. The current C0 number (83.3% strict/lenient, 100% valid SQL) is the baseline to beat.
