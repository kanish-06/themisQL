# themisQL

**themisQL** is a governed Text-to-SQL analytics engine that answers plain-English business questions over a PostgreSQL warehouse while exposing the exact SQL, semantic metric bindings, `EXPLAIN` cost diagnostics, and audit provenance behind every result.

Most "Ask Your Database" prototypes dump an entire raw schema into an LLM, tack `"only generate SELECT queries"` onto the system prompt, and pray the model obeys—a fragile "pray-to-prompt" posture that collapses under a single prompt injection or edge-case hallucination, exposing production databases to destructive writes, PII leaks, silent metric bugs (such as counting cancelled or test orders in revenue), expensive Cartesian scans, and unverified narrative summaries. **themisQL rejects prompt-level trust and treats the LLM strictly as an untrusted SQL generator** wrapped in deterministic systems engineering: dual-parser AST validation (`sqlglot` + `pglast`), database-enforced `ask_readonly` privilege isolation, hybrid schema pruning, versioned metric conformance, non-`ANALYZE` query-plan cost gating, bounded self-repair, append-only audit persistence, and programmatic result grounding.

* **Architecture & Milestone Plan:** [`themis-ql-plan.md`](themis-ql-plan.md)
* **Dataset Traps & Warehouse Semantics:** [`seed/data_card.md`](seed/data_card.md)
* **Milestone-by-Milestone Execution Log:** [`docs/PROGRESS.md`](docs/PROGRESS.md)

---

## How to Run `themisQL` (Step-by-Step)

### Prerequisites
Make sure these are installed before starting:
* **Docker Engine & Docker Compose v2** (Docker Desktop with WSL2 integration on Windows, or native Docker on Linux/macOS)
* **Python 3.12+ & [`uv`](https://docs.astral.sh/uv/)** (`uv` can provision Python 3.12 automatically)
* **Node.js 20+ & `npm`** (for the Next.js 16 frontend)
* **An LLM API Key** (OpenAI-compatible endpoint; configured by default for Google Gemini via Google AI Studio)

---

### Step 1: Clone the Repo & Configure `.env`
Docker Compose includes local-only database passwords so containers boot even without a `.env` file, **but you must add your `LLM_API_KEY` in `.env` before asking questions** so the SQL generator can call the model:

```bash
git clone https://github.com/kanish-06/themisQL themisQL
cd themisQL

cp -n .env.example .env
```

Open `.env` and set your API key (and adjust model/base URL if needed):
```dotenv
LLM_API_KEY=your_gemini_or_openai_compatible_api_key
```

---

### Step 2: Start PostgreSQL, Seed the Warehouse & Boot the API
Start the entire backend infrastructure with a single Docker Compose command:

```bash
docker compose up --build -d
```

What happens automatically during boot:
1. **`target-db`** (`postgres:16.16-bookworm`, exposed on `127.0.0.1:5433`) initializes `themis_target`, creates the restricted `ask_readonly` login role, and creates the `warehouse` and `analytics` schemas.
2. **`app-db`** (`pgvector/pgvector:0.8.7-pg16-bookworm`, exposed on `127.0.0.1:5434`) initializes `themis_app`, enables `pgvector`, and runs idempotent migrations `001_audit.sql` through `004_answer_payload.sql`.
3. **`seed`** waits for `target-db` to become healthy, deterministically generates 50,000 raw orders (`small` preset), populates all tables, recreates `analytics` views, applies grants, runs `ANALYZE`, and exits with code `0`.
4. **`api`** (exposed on `127.0.0.1:8000`) starts after seeding completes and passes `/readyz` across both databases.

Verify that every service is healthy and the warehouse is populated:

```bash
docker compose ps
curl -sf http://127.0.0.1:8000/readyz
docker compose exec target-db psql -U ask_readonly -d themis_target \
  -c "SELECT count(*) FROM analytics.orders;"
```
*(Expected output: `themisql-api-1`, `themisql-target-db-1`, and `themisql-app-db-1` show `Up (healthy)`, `/readyz` returns `{"status":"ready"}`, and the order count returns `45964`.)*

---

### Step 3: Build the Offline Schema Index Snapshot (Required for `C1`–`C3`)
Preset `C0` introspects the database directly, whereas **`C1`, `C2`, and `C3`** use hybrid lexical (`BM25`) + vector (`pgvector`) pruning from a snapshot stored in `app_db`. Run the indexer once after booting the databases:

```bash
set -a; [ -f .env ] && . ./.env; set +a
export TARGET_READONLY_DATABASE_URL="postgresql://ask_readonly:${ASK_READONLY_PASSWORD:-themis_readonly}@127.0.0.1:${TARGET_DB_PORT:-5433}/themis_target"
export APP_DATABASE_URL="postgresql://themis_app:${APP_DB_PASSWORD:-themis_app}@127.0.0.1:${APP_DB_PORT:-5434}/themis_app"

uv sync --all-packages
uv run python -c "
import os
from themis_core.schema_index.indexer import build_index
snap = build_index(
    target_dsn=os.environ['TARGET_READONLY_DATABASE_URL'],
    app_dsn=os.environ['APP_DATABASE_URL'],
)
print('Indexed snapshot:', snap.snapshot_id)
"
```

---

### Step 4: Install & Start Web UI
In your terminal, install frontend dependencies and launch the Next.js 16 App Router dev server:

```bash
npm --prefix apps/web install
npm --prefix apps/web run dev
```

Open **`http://localhost:3000`** in your browser:
1. Pick a pipeline preset (**`C0`** Baseline, **`C1`** Pruned, **`C2`** Glossary, or **`C3`** Full Gate).
2. Click any example chip (e.g., *"Net revenue by month"*) or type your own analytics question and click **Ask themisQL**.
3. Watch the live SSE pipeline timeline advance (`received` -> `triage` -> `context_build` -> `generate` -> `validate` -> `cost_check` -> `execute` -> `present` -> `done`), inspect the grounded summary and sortable results table, or open the **Governance & Provenance Drawer** to test **Replay Without LLM**.

---

### Optional: Run the FastAPI Backend Locally Without Docker (`--reload`)
If you are actively editing Python code under `apps/api/` or `core/` and want hot-reload instead of rebuilding the Docker `api` image:

```bash
# Keep target-db and app-db running in Docker, but stop the Docker api container
docker compose stop api

set -a; [ -f .env ] && . ./.env; set +a
export TARGET_READONLY_DATABASE_URL="postgresql://ask_readonly:${ASK_READONLY_PASSWORD:-themis_readonly}@127.0.0.1:${TARGET_DB_PORT:-5433}/themis_target"
export APP_DATABASE_URL="postgresql://themis_app:${APP_DB_PASSWORD:-themis_app}@127.0.0.1:${APP_DB_PORT:-5434}/themis_app"

uv run uvicorn themis_api.main:app --reload --port 8000
```

---

### Stopping & Resetting the Stack
* **Stop all containers (keep database data & audit history):**
  ```bash
  docker compose down
  ```
* **Full wipe & re-seed from scratch (removes Docker volumes):**
  ```bash
  docker compose down -v
  ```

---

## How the Pipeline Works (End-to-End Architecture)

Every question submitted to `themisQL` moves through an explicit finite-state machine (`RunState`) with bounded retries and append-only audit logging at every transition:

```text
User Question (C0 | C1 | C2 | C3)
  │
  ▼
[1. TRIAGE & CONTEXT_BUILD]
  ├─ C0: Full analytics schema introspection
  ├─ C1: Hybrid BM25 + pgvector schema pruning + FK-graph bridge expansion
  └─ C2/C3: + Versioned YAML semantic glossary injection & ambiguity detection
  │
  ▼
[2. GENERATE] ──► Untrusted LLM (OpenAI-compatible Gemini adapter + response cache)
  │
  ▼
[3. VALIDATE] ──► Dual-Parser AST Guardrails (sqlglot + pglast)
  ├─ Rejects DDL/DML, SET, stacked statements, writable CTEs, catalog probes, PII & forbidden functions
  ├─ Enforces metric/filter conformance (C2/C3) & rewrites outermost LIMIT
  └─ Mints unforgeable ValidatedSQL wrapper (or routes to bounded REPAIR loop, max 3 attempts)
  │
  ▼
[4. COST_CHECK] (C3) ──► Read-only EXPLAIN (FORMAT JSON) (never ANALYZE)
  ├─ Green: proceeds directly to execution
  ├─ Yellow: proceeds and attaches structured warnings (DONE_WITH_WARNINGS)
  └─ Red: routes to COST_RED repair or terminates with REJECTED_COST
  │
  ▼
[5. EXECUTE] ──► Hardened Executor (ask_readonly role, BEGIN READ ONLY, statement_timeout, ROLLBACK)
  │
  ▼
[6. PRESENT] ──► Deterministic formatter + LLM summary verified against returned cells
  ├─ Programmatic numeric/entity check drops ungrounded summaries (summary_grounding_failed)
  └─ Persists terminal outcome & answer_payload JSONB to append-only audit store
```

### Pipeline Configurations (`C0`–`C3`)
* **`C0` (`Baseline`):** Introspects the full `analytics` schema and runs single-shot SQL generation with AST guardrails and read-only execution, without schema pruning, semantic glossary rules, repair loops, or cost gating.
* **`C1` (`Pruned`):** Replaces full-schema prompting with hybrid lexical (`BM25`) + dense vector (`pgvector`) retrieval and foreign-key bridge expansion to pass only relevant tables and columns to the LLM.
* **`C2` (`Glossary`):** Adds versioned YAML semantic catalog bindings (`semantic/glossary.yaml`, `tables.yaml`, `examples.yaml`), ambiguity clarification (`NEEDS_CLARIFICATION`), automatic default exclusions (e.g., `is_test = false`), and AST conformance checks.
* **`C3` (`Full Gate`):** Enables the complete production pipeline—pruned schema, semantic glossary conformance, bounded 3-attempt self-repair (`SYNTAX`, `MISSING_COLUMN`, `POLICY_SCOPE`, `COST_RED`), and the pre-execution `EXPLAIN (FORMAT JSON)` cost gate.

---

## Project Status (`M0`–`M9`)

| Milestone | Scope & Deliverables | Status |
| :--- | :--- | :--- |
| **M0 — Foundations** | Docker Compose stack (`target-db`, `app-db`, `seed`, `api`), deterministic 50K-order warehouse seeder, `analytics` view layer, and `ask_readonly` privilege setup | Complete |
| **M1 — Walking Skeleton & Eval v0** | OpenAI-compatible Gemini client with deterministic response caching, `C0` pipeline, gold SQL validation, and recorded `C0` dev baseline | Complete |
| **M2 — Guardrails & Sandbox** | Dual-parser AST engine (`sqlglot` + `pglast`), `ValidatedSQL`-only executor, AST `LIMIT` rewriting, 216-case labeled corpus, and Hypothesis property fuzzing | Complete |
| **M3 — State Machine, Repair & Audit** | Explicit FSM orchestrator, bounded 3-attempt repair loop, SSE streaming, append-only PostgreSQL audit store (`SQLSTATE 55000` triggers), and zero-LLM replay | Complete |
| **M4 — Schema Index & Pruning** | Hybrid BM25 + `pgvector` schema snapshot indexer, FK-graph bridge expansion, startup schema drift detection, and `C1` `recall@k` evaluation | Complete |
| **M5 — Semantic Glossary & Conformance** | Versioned YAML catalogs (7 metrics, 6 dimensions, 10 tables, 10 examples), `C2` glossary prompt/AST conformance repair, and offline CI semantic linter | Complete |
| **M6 — Cost & Latency Gate** | Read-only non-`ANALYZE` `EXPLAIN (FORMAT JSON)` planner inspection, Green/Yellow/Red thresholds, `C3` config, and `explain_summary` JSONB audit persistence | Complete |
| **M7 — Grounded Presenter & Web UI** | Programmatic numeric/entity grounding verifier, unified typed API contracts, dark-first Next.js 16 App Router UI (`apps/web`), and E2E integration tests | Complete |
| **M8 — Full Benchmark** | ~49 held-out evaluation cases, `C0`–`C4` ablation (3 runs each with confidence intervals), failure taxonomy, and published benchmark report | Pending |
| **M9 — Polish** | Architecture diagram, `docs/THREAT_MODEL.md`, 10-minute stranger quickstart verification, demo walkthrough video, and deployment packaging | Pending |

---

## API Endpoints (`apps/api`)

| Method & Path | Purpose |
| :--- | :--- |
| `GET /healthz` / `GET /readyz` | Process liveness and dual-database (`target-db` + `app-db`) readiness probes |
| `POST /ask` | Synchronous pipeline execution (`config: "c0"\|"c1"\|"c2"\|"c3"`) returning typed results, grounded summary, warnings, and full provenance |
| `POST /ask/stream` | Server-Sent Events (SSE) stream emitting real-time `transition` frames followed by the final `result` payload |
| `GET /ask/{id}` | Reconstructs a persisted answer snapshot (`answer_payload`) and audit trace by request ID |
| `GET /ask/{id}/events` | Streams recorded FSM state transitions for an existing audit run |
| `POST /ask/{id}/replay` | Re-executes the stored `ValidatedSQL` directly against `ask_readonly` with zero LLM calls and persists a linked replay audit record |

---

## Repository Layout

```text
apps/
  api/      FastAPI service (/healthz, /readyz, /ask, /ask/stream, SSE, audit & replay)
  web/      Dark-first Next.js 16 + TypeScript + Tailwind frontend (timeline, provenance, replay)
core/       AST guardrails, hardened executor, schema introspector, M3 FSM/repair/audit,
            M4 hybrid index/pruning, M5 semantic layer, M6 cost gate, M7 grounded presenter
llm/        OpenAI-compatible LLMClient, structured system/user prompts, response cache
semantic/   Versioned glossary.yaml, tables.yaml, and examples.yaml (M5)
seed/       Deterministic Faker/NumPy generator, loader, views, data card, golden aggregates
eval/       Gold-validated cases, result comparator, C0–C3 evaluation CLI, baseline reports
infra/      Target/app database init SQL, role settings, and idempotent migrations (001–004)
docs/       Milestone progress log (PROGRESS.md) and upcoming M8/M9 reports
tests/      Real PostgreSQL 16 integration tests via testcontainers
```

---

## M1 `C0` Baseline & Evaluation CLI

All 12 dev benchmark cases are gold-validated. Running `C0` with `gemini-3.1-flash-lite` and response caching enabled achieved **10/12 strict (83.3%)** and **10/12 lenient (83.3%)** execution accuracy with a **100% valid-SQL rate**; both misses stem from the model proactively adding `is_test = false` when the prompt did not explicitly request filtering test accounts. Full breakdowns and caveats are documented in [`eval/reports/c0_baseline.md`](eval/reports/c0_baseline.md) and [`docs/PROGRESS.md`](docs/PROGRESS.md).

```bash
set -a; . ./.env; set +a
export TARGET_DATABASE_URL="postgresql://ask_readonly:${ASK_READONLY_PASSWORD}@127.0.0.1:${TARGET_DB_PORT:-5433}/themis_target"
uv run themis-eval validate --cases eval/cases/m1_draft.yaml --write
uv run themis-eval baseline --cases eval/cases/m1_draft.yaml --split dev \
  --markdown eval/reports/c0_baseline.md --jsonl eval/reports/c0_baseline.jsonl
```

---

## Development & Verification Checks

```bash
uv sync --all-packages
uv run ruff format --check .
uv run ruff check .
uv run mypy
uv run python -m themis_core.semantic.linter     # offline semantic catalog & eval linter
uv run pytest -m "not integration"
uv run pytest -m integration                     # requires a running Docker daemon
npm --prefix apps/web run typecheck
npm --prefix apps/web run build
uv run pre-commit install                        # optional local hooks: hygiene, ruff, mypy
```

### Verification Coverage (Post-M7)
* **Unit, Property & Eval Tests (`717` passed):** Covers API probes, deterministic data generation, refund caps and status/event invariants, the **216-case** labeled guardrail corpus (`107` allow / `109` reject), Hypothesis AST fuzzing, schema pruning, semantic conformance, cost rules, and numeric/entity presenter grounding.
* **PostgreSQL 16 Integration Tests (`54` passed):** Boots real PostgreSQL 16 `testcontainers` using the exact Compose bootstrap SQL and seed loader, verifying role privileges, timeouts, golden aggregates, audit immutability, cost gating, and end-to-end `/ask`, `/ask/stream`, and `/replay` persistence.
* **Static Analysis, Linting & Frontend Build:** `ruff` clean (`155` files), `mypy` clean (`142` source files), semantic linter clean (`3` catalogs, `10` examples, `12` eval cases), seed generator tests clean (`5` tests), and `apps/web` TypeScript + Next.js 16 Turbopack production build clean.
* **Dependency Integrity:** `uv.lock` remains unchanged through M7 with zero unauthorized third-party Python dependencies.

### Seed Determinism
`uv.lock` pins the exact Faker and NumPy versions used by `seed/`. The determinism suite (`seed/tests/test_generator.py`) asserts a SHA-256 digest of every generated row against a committed value; any lockfile update to Faker or NumPy must be treated as an intentional dataset change reviewed alongside `seed/golden_aggregates.json` and `seed/data_card.md`.

---

## Defense-in-Depth Security Boundary

`themisQL` enforces read-only safety at three independent layers so a single bypass cannot compromise data integrity or confidentiality:

1. **PostgreSQL Privilege Isolation (`ask_readonly`):**
   * `ask_readonly` is a `LOGIN` role with no `SUPERUSER`, `CREATEDB`, `CREATEROLE`, `REPLICATION`, or `BYPASSRLS` privileges, capped at `CONNECTION LIMIT 10`.
   * All `PUBLIC` defaults on the database and schemas are revoked; `ask_readonly` receives only `USAGE` on `analytics` and `SELECT` on its curated views, keeping the raw `warehouse` schema completely inaccessible.
   * Role-level GUC defaults (`infra/target-db/sql/10_roles.sql`) configure `default_transaction_read_only = on`, `statement_timeout = 3s` (`ASK_READONLY_STATEMENT_TIMEOUT` in `infra/target-db/role_settings.env`), `lock_timeout = 1s`, `idle_in_transaction_session_timeout = 5s`, `temp_file_limit = 64MB`, `work_mem = 8MB`, and `search_path = analytics, pg_catalog`.
   * **Hard Privilege Proof:** Because a PostgreSQL session can override session-settable GUCs via `SET default_transaction_read_only = off`, `tests/integration/test_readonly_privileges.py` and `tests/integration/test_guardrail_sandbox.py` explicitly run that `SET` command as `ask_readonly` and prove that `INSERT`, `UPDATE`, `DELETE`, `DROP`, and `CREATE` still fail with `SQLSTATE 42501` (`insufficient_privilege`).
2. **Dual-Parser AST Guardrail Engine (`sqlglot` + `pglast`):**
   * Rejects non-`SELECT` statements, `SET` commands, stacked queries, writable CTEs, `pg_catalog`/`information_schema` probing, PII columns, and forbidden functions (`pg_sleep`, `dblink`, file/advisory lock helpers).
   * Rewrites the AST to inject or clamp the outermost `LIMIT` and serializes only the sanitized AST into an unforgeable `ValidatedSQL` wrapper.
3. **Hardened Query Executor:**
   * Accepts only `ValidatedSQL` instances, executes inside `BEGIN READ ONLY` + `SET LOCAL statement_timeout`, issues an unconditional `ROLLBACK`, and enforces an application-level cancellation watchdog.

---

## Implementation & Scope Notes

* **Append-Only Audit Store (`app-db`):** Startup lifespan applies `001_audit.sql` through `004_answer_payload.sql`. Database triggers (`SQLSTATE 55000`) block `UPDATE` and `DELETE` on `audit.attempts` and `audit.outcomes`. `answer_payload jsonb` is persisted once on the terminal outcome `INSERT`, while legacy rows with `NULL` payloads remain readable via `GET /ask/{id}`.
* **Confirmed Plan Deviations:**
  * `C3` includes the M6 cost gate (`pruned + glossary + bounded repair + cost gate`), whereas the initial plan table placed the cost gate in `C4`.
  * `Yellow` cost-gate plans execute normally and propagate structured warnings to `DONE_WITH_WARNINGS` without reducing `statement_timeout`.
* **Local-Only Defaults:** `.env.example` credentials and Compose defaults are strictly for local development; do not expose `/ask` beyond localhost without adding authentication and rate limiting.