# themisQL core

`themis_core` holds the deterministic modules around the untrusted SQL generator:
the pure AST guardrail engine, hardened read-only executor, schema introspection
and C0 pipeline. Cost inspection, retrieval and presenter are later milestones.

## Modules

- **`guardrails/`** — pure AST engine (no network/DB I/O): sqlglot Postgres
  parsing, pglast statement count/type cross-check, root/forbidden-node checks,
  function allowlist + `generate_series` cost flag, CTE-aware relations/PII
  policy, advisory schema qualification, outermost LIMIT injection/clamping,
  AST-only serialization, post-serialization sqlglot + pglast revalidation,
  `GuardrailReport` and unforgeable `ValidatedSQL` minted by `validate_sql`.
  Unit coverage includes a committed 216-case labeled benign/adversarial corpus
  (`core/tests/corpus/guardrail_corpus.yaml`) and Hypothesis property fuzzing
  over arbitrary text, SQL fragments, comment/quote injections and structural
  mutations.
- **`config.py`** — `PipelineConfig` and the only implemented preset, C0
  (`full_ddl`, no glossary, no repair, no cost gate).
- **`role_settings.py`** — loads and validates the single
  `ASK_READONLY_STATEMENT_TIMEOUT` constant. Resolution order: explicit value →
  environment → `THEMIS_ROLE_SETTINGS_FILE` → repo copy of
  `infra/target-db/role_settings.env`.
- **`executor.py`** — `execute_readonly(dsn, validated_sql, max_rows=..., ...)`.
  Accepts only `ValidatedSQL`, connects to `target_db`, runs explicit
  `BEGIN READ ONLY`, applies `SET LOCAL statement_timeout`, fetches `max_rows + 1`
  rows to detect truncation, always executes `ROLLBACK`/closes in `finally`, and
  uses an app-side cancellation watchdog as a timeout backstop.
- **`schema.py`** — introspects the curated `analytics` views and columns
  (names, types, comments) from `pg_catalog`, renders deterministic synthetic
  full DDL for C0, and exposes a SHA-256 schema fingerprint.
- **`pipeline.py`** — `run_c0(...)`: full DDL → `LLMClient.generate` → guardrail
  validation/rewrite → executor, returning validated SQL, rows, truncation,
  latencies, schema/prompt hashes, guardrail report and policy rejection details.
  Used by both `POST /ask` and the eval baseline runner.

## Safety boundary

Only `ValidatedSQL` produced by `validate_sql` reaches the executor; raw model
SQL is never executed. The guardrail engine rejects non-SELECT/stacked/catalog/
PII/forbidden-function SQL and serializes the final LIMIT-rewritten AST, with
both sqlglot and pglast verifying the parse cross-check and final output. The
`ask_readonly` PostgreSQL role remains the authoritative DB-side boundary. The
216-case corpus, Hypothesis property fuzzing and
`tests/integration/test_guardrail_sandbox.py` cover the adversarial and
end-to-end sandbox paths. Current local verification: **441 non-integration
tests** and **22 PostgreSQL 16 integration tests** pass; the corpus has
**216 labeled cases** (107 allow / 109 reject).

## Example

```python
from themis_core.executor import execute_readonly
from themis_core.guardrails import validate_sql
from themis_core.schema import introspect_analytics

dsn = "postgresql://ask_readonly:...@127.0.0.1:5433/themis_target"
snapshot = introspect_analytics(dsn)
validated = validate_sql(
    "SELECT count(*) FROM analytics.orders",
    snapshot,
    max_rows=10,
)
result = execute_readonly(dsn, validated, max_rows=10)
print(result.rows, result.truncated, validated.report.to_dict())
```

## Checks

```bash
uv run pytest core/tests -q
uv run pytest -m integration tests/integration/test_readonly_executor.py \
  tests/integration/test_guardrail_sandbox.py \
  tests/integration/test_schema_introspection.py -q
uv run ruff check core && uv run mypy
```
