# themisQL core

`themis_core` holds the deterministic modules around the untrusted SQL generator.
M1 Part B adds the minimal local query path; the AST guardrail engine, cost
inspector, retrieval and presenter are later milestones.

## Modules

- **`config.py`** — `PipelineConfig` and the only implemented preset, C0
  (`full_ddl`, no glossary, no repair, no cost gate).
- **`role_settings.py`** — loads and validates the single
  `ASK_READONLY_STATEMENT_TIMEOUT` constant. Resolution order: explicit value →
  environment → `THEMIS_ROLE_SETTINGS_FILE` → repo copy of
  `infra/target-db/role_settings.env`.
- **`executor.py`** — `execute_readonly(dsn, sql, max_rows=..., ...)`. Connects
  to `target_db`, runs explicit `BEGIN READ ONLY`, applies
  `SET LOCAL statement_timeout`, fetches `max_rows + 1` rows to detect
  truncation, and always executes `ROLLBACK`/closes in `finally`.
- **`schema.py`** — introspects the curated `analytics` views and columns
  (names, types, comments) from `pg_catalog`, renders deterministic synthetic
  full DDL for C0, and exposes a SHA-256 schema fingerprint.
- **`pipeline.py`** — `run_c0(...)`: full DDL → `LLMClient.generate` → executor,
  returning SQL, rows, truncation, latencies, schema/prompt hashes and
  provenance. Used by both `POST /ask` and the future eval baseline runner.

## Safety: unsafe beyond localhost

`executor.py` and `pipeline.py` are **UNSAFE BEYOND LOCALHOST** in M1. Generated
SQL is executed without parsing, AST policy, allow-listing, LIMIT rewriting or
catalog blocking. The only real boundary is the `ask_readonly` database role plus
the localhost-only development stack. Do not expose `/ask` to a network until M2.

## Example

```python
from themis_core.executor import execute_readonly

result = execute_readonly(
    "postgresql://ask_readonly:...@127.0.0.1:5433/themis_target",
    "SELECT count(*) FROM analytics.orders",
    max_rows=10,
)
print(result.rows, result.truncated)
```

## Checks

```bash
uv run pytest core/tests -q
uv run pytest -m integration tests/integration/test_readonly_executor.py \
  tests/integration/test_schema_introspection.py -q
uv run ruff check core && uv run mypy
```
