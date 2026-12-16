# themisQL

themisQL answers plain-English questions over a database and shows the exact SQL,
metric definitions and execution metadata behind every answer. The model is
treated as an untrusted SQL generator; the surrounding validation, database
sandbox and evaluation are deterministic engineering.

This repository has completed **M0 (Foundations)**, **M1 (walking skeleton
plus eval v0)**, **M2 (Guardrails and Sandbox)**, **M3 (State Machine,
Bounded Repair Loop, and Audit Store)**, **M4 (Schema Index and Pruning)**,
**M5 (Metric Glossary and Conformance)**, **M6 (Cost & Latency Gate)**, and
**M7 (Presenter Grounding, Web Frontend & Final Evaluation)**: a bootable local
stack, a populated and documented target database, a hardened read-only role,
the unified M3 orchestration pipeline with bounded repair and audit persistence,
SSE streaming endpoints (`POST /ask/stream`, `GET /ask/{id}/events`), audit
inspection (`GET /audit/{id}`, `POST /audit/{id}/replay`), schema index with
hybrid BM25+vector retrieval and FK-graph pruning, schema drift detection, C1
eval with `recall@k`, a recorded C1 baseline, versioned semantic catalogs (7
metrics, 6 dimensions, 10 tables, 10 examples), C2 glossary-aware context + AST
conformance/repair, an offline CI semantic linter, the M6 read-only `EXPLAIN
(FORMAT JSON)` cost gate with Green/Yellow/Red rules, `C3` (pruned + glossary +
bounded repair + cost gate), `explain_summary` JSONB audit persistence, and
real-PostgreSQL cost-gate integration tests. **M7** adds deterministic grounded
summaries with programmatic numeric/entity verification, typed full-provenance
responses for `POST /ask`, `/ask/stream`, `GET /ask/{id}`, SSE and
`POST /ask/{id}/replay`, `config: "c0"|"c1"|"c2"|"c3"` selection, CORS for
`http://localhost:3000`, and a working Next.js + TypeScript + Tailwind frontend
with live pipeline timeline, provenance drawer, and replay button. The pure AST
guardrail engine, AST-serialized LIMIT rewriting, `ValidatedSQL`-only executor,
a **216-case** labeled benign/adversarial corpus, Hypothesis property fuzzing,
and end-to-end PostgreSQL 16 sandbox tests are all wired.

Architecture and milestone plan: [`themis-ql-plan.md`](themis-ql-plan.md).
Dataset traps and semantics: [`seed/data_card.md`](seed/data_card.md).

## Quickstart

Prerequisites: Docker Engine with Compose v2, `uv`, and Python 3.12 (uv can
provide it). The Compose stack uses local-only default passwords so it starts
without a `.env`; to override them, copy `.env.example` to `.env` and edit it.

```bash
docker compose up --build
```

What happens:

1. `target-db` (`postgres:16.16-bookworm`) initializes `themis_target`, creates
   the `ask_readonly` login role, and creates the `warehouse` and `analytics`
   schemas.
2. `app-db` (`pgvector/pgvector:0.8.7-pg16-bookworm`) initializes `themis_app`,
   enables the `vector` extension and applies the idempotent migrations
   `001_audit.sql` (append-only `audit` schema), `002_schema_index.sql`
   (schema-index tables), `003_cost_summary.sql` (`explain_summary jsonb` on
   `audit.attempts` and `audit.outcomes`) and `004_answer_payload.sql`
   (`answer_payload jsonb` written on the single append-only outcome insert).
3. `seed` waits for `target-db` to be healthy, generates the deterministic
   `small` preset (50,000 orders), loads it, recreates the `analytics` views,
   applies grants and runs `ANALYZE`, then exits successfully.
4. `api` starts after the seed job completes and both databases are healthy.
   Its healthcheck calls `/readyz`, which pings both databases.

Verify from another terminal:

```bash
docker compose ps
docker compose logs seed
curl http://127.0.0.1:8000/readyz
docker compose exec target-db psql -U ask_readonly -d themis_target \
  -c "select count(*) from analytics.orders"
```

The last query should return `45964`. `docker compose down` stops the stack;
`docker compose down -v` removes the volumes so the target database bootstrap
runs again on the next `up`. The one-shot `seed` service re-seeds on each `up`.

Localhost ports (override in `.env`): API `8000`, target DB `5433`, app DB `5434`.

## M1 C0 baseline

All 12 dev benchmark cases are gold-validated. With `gemini-3.1-flash-lite` and
the response cache enabled, C0 scored **10/12 strict (83.3%)**, **10/12 lenient
(83.3%)** with a **100% valid-SQL rate**; the two misses add `is_test = false`
when the question did not ask for a test-account filter. Full results and
caveats are in [`eval/reports/c0_baseline.md`](eval/reports/c0_baseline.md) and
[`docs/PROGRESS.md`](docs/PROGRESS.md).

```bash
set -a; . ./.env; set +a
export TARGET_DATABASE_URL="postgresql://ask_readonly:${ASK_READONLY_PASSWORD}@127.0.0.1:${TARGET_DB_PORT:-5433}/themis_target"
uv run themis-eval validate --cases eval/cases/m1_draft.yaml --write
uv run themis-eval baseline --cases eval/cases/m1_draft.yaml --split dev \
  --markdown eval/reports/c0_baseline.md --jsonl eval/reports/c0_baseline.jsonl
```

## Repository layout

```text
apps/api/   FastAPI app (/healthz, /readyz, /ask, SSE, audit/replay, typed contracts)
apps/web/   Next.js frontend (M7 Steps 4–5; scaffold pending)
core/       AST guardrails, hardened executor, schema introspection, C0 pipeline,
            M3 orchestration/repair/audit, M4 index/pruning, M5 semantic layer,
            M6 cost gate (plan parser, read-only explainer, rules, gate stage)
llm/        OpenAI-compatible LLMClient, prompts, response cache
semantic/   versioned glossary.yaml, tables.yaml, examples.yaml (M5)
seed/       deterministic generator, loader, schema/views, data card, golden aggregates
eval/       cases, comparator, gold validation, C0 baseline, reports
infra/      target/app database init SQL and bootstrap scripts
docs/       architecture, threat model, benchmark report
tests/      integration tests (testcontainers)
```

## Development checks

```bash
uv sync --all-packages
uv run ruff format --check .
uv run ruff check .
uv run mypy
uv run python -m themis_core.semantic.linter     # offline catalog/lint check
uv run pytest -m "not integration"
uv run pytest -m integration      # requires a running Docker daemon
uv run pre-commit install         # optional local hooks: hygiene, ruff, mypy
```

Unit tests cover the API liveness probe, deterministic generation, the pinned
seed digest, refund caps and status/event invariants, the 216-case guardrail
corpus and Hypothesis property fuzzing. Integration tests use testcontainers to
boot a real PostgreSQL 16 container, run the same bootstrap SQL and seed loader
as Compose, and verify role privileges, timeout behavior, the golden aggregates
and the guardrail-to-executor sandbox path. GitHub Actions runs lint, type check,
unit tests and the integration job separately.

Current local verification after M7: **717 non-integration tests passed** (54
integration tests deselected), **54 integration tests passed** against real
PostgreSQL 16 testcontainers (Docker socket available), `uv run python -m
themis_core.semantic.linter` passes (3 catalogs, 10 examples, 12 eval cases),
`uv run pytest seed/tests/test_generator.py -q` passes (5 tests), and ruff
format/check (155 files) and mypy (142 source files) are clean. The committed
guardrail corpus still has **216 labeled cases** (107 allow / 109 reject).
`uv.lock` is unchanged through M7; no third-party dependency was added.

### Seed determinism

`uv.lock` pins the exact Faker and NumPy versions used by the seed generator. The
determinism test (`seed/tests/test_generator.py`) asserts a SHA-256 digest of
every generated row against a committed value, so the test **depends on those
pinned versions**. Updating Faker or NumPy in the lock can change the digest;
treat that as an intentional dataset change and review it together with
`seed/golden_aggregates.json` and `seed/data_card.md`.

## Security boundary of the read-only role

`ask_readonly` has LOGIN, no superuser/createdb/createrole/replication/bypassrls,
CONNECTION LIMIT 10, and only `USAGE` on `analytics` plus `SELECT` on its views.
PUBLIC defaults on the database, `public` schema and both schemas are revoked;
the raw `warehouse` schema is not reachable by the role. The role owner (the
seed/admin login) is the only account that can modify data.

Role-level settings are applied from `infra/target-db/sql/10_roles.sql`:
`default_transaction_read_only=on`, `statement_timeout` (single named constant
`ASK_READONLY_STATEMENT_TIMEOUT=3s` in `infra/target-db/role_settings.env`, used
by both the role bootstrap SQL and the integration timeout test),
`lock_timeout=1s`, `idle_in_transaction_session_timeout=5s`,
`temp_file_limit=64MB`, `work_mem=8MB` and `search_path=analytics, pg_catalog`.

**The privilege model, not these GUC defaults, is the boundary.** PostgreSQL
lets a session change session-settable defaults such as
`default_transaction_read_only` or `statement_timeout` if it can run arbitrary
SQL. The integration test
`tests/integration/test_readonly_privileges.py` and the M2 sandbox test
`tests/integration/test_guardrail_sandbox.py` demonstrate this directly: as
`ask_readonly` they run `SET default_transaction_read_only = off`, then attempt
INSERT, UPDATE, DELETE, DROP and CREATE, and assert every one still fails with
SQLSTATE `42501` (`insufficient_privilege`). The defaults are defense in depth; the hardened
executor additionally uses `BEGIN READ ONLY`, `SET LOCAL statement_timeout`,
`ROLLBACK` and an app-side cancellation watchdog, and accepts only
`ValidatedSQL` minted by the AST guardrail engine. The guardrail engine rejects
`SET`, stacked statements, writable CTEs, catalog probing, PII columns and
forbidden functions, and serializes only the rewritten AST. A normal PostgreSQL
role cannot be denied reads of `pg_catalog`/`information_schema` without
breaking the server, so catalog blocking belongs to the guardrail layer.

## Current scope notes

- `app-db` enables pgvector and owns the append-only `audit` schema. The API
  startup lifespan applies idempotent migrations (`001_audit.sql`,
  `002_schema_index.sql`, `003_cost_summary.sql`, `004_answer_payload.sql`); the
  audit store, replay primitives, `explain_summary` JSONB persistence and final
  `answer_payload` snapshots are wired. Legacy audits with null answer payloads
  remain readable through `GET /ask/{id}`.
- `seed` supports one `small` preset. No `pg_dump` binary is committed; the
  generator is the source of truth. Deferred seed v1 traps are listed in
  `seed/data_card.md`.
- M3 executes only guardrail-validated, AST-serialized SQL with injected/clamped
  LIMIT. The unified orchestrator, bounded repair loop, SSE streaming
  (`POST /ask/stream`, `GET /ask/{id}/events`), audit inspection
  (`GET /audit/{id}`, `POST /audit/{id}/replay`), and startup migrations are
  complete. M4 schema retrieval/pruning and drift checks are complete; M5
  glossary catalogs, C2 glossary-aware context, AST conformance/repair and the
  offline semantic linter are complete. M6 adds `CostGateStage` with read-only
  `EXPLAIN (FORMAT JSON)` (never `ANALYZE`), configurable Green/Yellow/Red
  thresholds, `C3_CONFIG` (pruned + glossary + bounded repair + cost gate) and
  `explain_summary` audit columns. M7 Steps 1–3 add deterministic grounded
  summaries with programmatic numeric/entity verification, typed full-provenance
  responses for `POST /ask`, `/ask/stream`, `GET /ask/{id}`, SSE and
  `POST /ask/{id}/replay`, plus `config: "c0"|"c1"|"c2"|"c3"` selection and CORS
  for `http://localhost:3000`. The Next.js frontend (M7 Steps 4–5) does not
  exist yet; do not expose `/ask` beyond localhost.
- M6 deviations confirmed for this project: `C3` includes the cost gate (the
  plan's ablation table placed it in C4), and Yellow plans execute normally with
  warnings propagated to `DONE_WITH_WARNINGS` without a reduced timeout.
- `.env.example` values and the Compose defaults are for local development only.
