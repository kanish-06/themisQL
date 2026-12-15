# themisQL

themisQL answers plain-English questions over a database and shows the exact SQL,
metric definitions and execution metadata behind every answer. The model is
treated as an untrusted SQL generator; the surrounding validation, database
sandbox and evaluation are deterministic engineering.

This repository is at **Milestone M0 (Foundations)**: a bootable local stack with
a populated target database, a hardened read-only role, a documented seed data
card, golden-aggregate tests and CI. It deliberately contains **no** LLM calls,
query endpoint, guardrail engine or frontend yet.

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
2. `app-db` (`pgvector/pgvector:0.8.7-pg16-bookworm`) initializes `themis_app`
   and enables the `vector` extension.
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

## Repository layout

```text
apps/api/   FastAPI app (M0: /healthz and /readyz only)
apps/web/   reserved for the Next.js frontend (M7)
core/       pure modules: guardrails, cost, executor, retrieval, presenter (M1+)
llm/        LLMClient interface, prompts, cache (M1+)
semantic/   glossary.yaml, tables.yaml, examples.yaml (M5)
seed/       deterministic generator, loader, schema/views, data card, golden aggregates
eval/       benchmark cases, comparator, runner, reports (M1+)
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
uv run pytest -m "not integration"
uv run pytest -m integration      # requires a running Docker daemon
uv run pre-commit install         # optional local hooks: hygiene, ruff, mypy
```

Unit tests cover the API liveness probe, deterministic generation, the pinned
seed digest, refund caps and status/event invariants. Integration tests use
testcontainers to boot a real PostgreSQL 16 container, run the same bootstrap
SQL and seed loader as Compose, and verify role privileges, timeout behavior and
the golden aggregates. GitHub Actions runs lint, type check, unit tests and the
integration job separately.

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
`tests/integration/test_readonly_privileges.py` demonstrates this directly: as
`ask_readonly` it runs `SET default_transaction_read_only = off`, then attempts
INSERT, UPDATE, DELETE, DROP and CREATE, and asserts every one still fails with
`insufficient_privilege`. The defaults are defense in depth; in the application
path the future executor will additionally use `BEGIN READ ONLY`, `SET LOCAL`
timeouts and app-side cancellation, and the AST layer will reject `SET`,
stacked statements and catalog probing. A normal PostgreSQL role cannot be
denied reads of `pg_catalog`/`information_schema` without breaking the server,
so catalog blocking belongs to the guardrail layer.

## M0 scope notes

- `app-db` only enables pgvector; no application tables or migrations exist yet.
- `seed` supports one `small` preset. No `pg_dump` binary is committed; the
  generator is the source of truth. Deferred seed v1 traps are listed in
  `seed/data_card.md`.
- `.env.example` values and the Compose defaults are for local development only.
