# themisQL core

`themis_core` holds the deterministic modules around the untrusted SQL generator:
the pure AST guardrail engine, hardened read-only executor, schema introspection,
C0/C1/C2/C3 pipeline orchestration, M3 repair/audit primitives, M4 schema
indexing/pruning, the M5 semantic catalog/resolver/conformance/linter, the M6
EXPLAIN cost gate, and the M7 grounded presenter with deterministic summary
verification and metric bindings provenance.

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
- **`config.py`** — `PipelineConfig` presets: `C0` (`full_ddl`, no glossary, no
  repair, no cost gate), `C0_REPAIR` (`full_ddl` + bounded repair), `C1`
  (`pruned` schema, single shot), `C2` (`pruned` + glossary, single shot), and
  `C3` (`pruned` + glossary + bounded repair + cost gate). `C0_CONFIG`,
  `C0_REPAIR_CONFIG`, `C1_CONFIG`, `C2_CONFIG` and `C3_CONFIG` are exported.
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
- **`pipeline.py`** — `run_pipeline(...)`: full M3 unified orchestrator (FSM, stage
  hooks, generation, validation, cost check, execution, presentation, bounded
  repair loop, `INFRA` retries, event emission, audit persistence).
  `run_c0(...)`: single-shot C0 preset (`repair=False`), full DDL →
  `LLMClient.generate` → guardrail validation/rewrite → executor, returning
  validated SQL, rows, truncation, latencies, schema/prompt hashes, guardrail
  report and policy rejection details. Used by both `POST /ask` and the eval
  baseline runner.
- **`cost/`** — M6 cost gate: `plan.py` recursively parses PostgreSQL
  `EXPLAIN (FORMAT JSON)` output into `ExplainSummary` (root/max rows and cost,
  sequential scans, nested loops, Cartesian joins, Sort/Hash nodes, node count
  and deterministic SHA-256 plan digest). A `Nested Loop` is treated as
  Cartesian only when it has no `Join Filter`, its inner subtree has no
  parameterized `Index Cond` / `Recheck Cond` / `Filter`, and
  `outer_rows * inner_rows > 10_000`. `explain.py` runs strictly
  `BEGIN READ ONLY`, `SET LOCAL statement_timeout`, then
  `EXPLAIN (FORMAT JSON) <validated.sql>` (never `ANALYZE`), with unconditional
  `ROLLBACK`/close. `rules.py` defines `CostThresholds` (defaults:
  `max_total_cost=1_000_000`, `max_estimated_rows=100_000`,
  `max_seq_scan_rows=10_000`, `yellow_cost_ratio=0.5`,
  `expensive_node_cost=1_000`) and deterministic Green/Yellow/Red
  classification with structured warnings and optimization hints. `gate.py`
  provides `CostGateStage`, which maps EXPLAIN failures to Yellow
  `cost_explain_unavailable` warnings.
- **`orchestration/`** — M3 primitives: typed `RunState`/`StateMachine` with a
  monotonic event `seq`, stage hooks (`TRIAGE`, full-DDL/pruned/glossary-aware
  `CONTEXT_BUILD`, cost check with `PassThroughCostCheck` or `CostGateStage`,
  grounded `PRESENT`), the `FailureClass` taxonomy, shared three-generation
  repair ledger with wall-clock and normalized-AST duplicate checks,
  attempt/audit records, `PostgresAuditStore` and replay. When
  `app_database_url` is supplied, `run_pipeline` selects
  `GlossaryAwareContextBuilder` for glossary configs and `PrunedContextBuilder`
  for pruned configs; otherwise it falls back to full DDL. With
  `config.cost_gate` enabled, each validated attempt enters `COST_CHECK` once:
  Green/Yellow proceed to `EXECUTE` (Yellow warnings reach
  `DONE_WITH_WARNINGS`), while Red emits `FailureClass.COST_RED` and either
  repairs via `GENERATE` with deterministic hints or terminates in
  `REJECTED_COST` (`error_code="cost_red"`). `explain_summary` JSONB is
  persisted on `audit.attempts` and `audit.outcomes` by
  `003_cost_summary.sql` and exposed on `PipelineResult`.
- **`presenter/`** — M7 grounded presenter (`GroundedPresenter`) with
  deterministic summary generation and programmatic grounding verification
  (`verify_grounding`). Checks numeric claims against execution rows and entity
  references against schema; ungrounded summaries are dropped with
  `summary_grounding_failed` warning. Produces structured `GroundingReport`
  (`passed`, `summary_retained`, `numbers_checked`, `entities_checked`,
  `issues`) and serializes `MetricBindings` for the provenance drawer via
  `metric_bindings_to_dict`.
- **`semantic/`** — M5 versioned catalogs (`themis_core.semantic.loader`) with
  Pydantic-validated `glossary.yaml`/`tables.yaml`/`examples.yaml`, deterministic
  metric/entity resolver (`resolver.py`), AST conformance checker
  (`conformance.py`) producing `POLICY_SCOPE` failures for the repair loop, and
  the offline `linter.py` CLI (`python -m themis_core.semantic.linter`) that
  checks schemas, PostgreSQL SQL parsing, table/column references (catalog,
  optional `SchemaSnapshot`/`--db-url`) and zero question/normalized-SQL overlap
  with `eval/cases/*.yaml`.
- **`sanitization.py`** — deterministic error sanitization shared by the executor
  and repair feedback: redacts DSNs, hosts, paths, row values and detail/context
  payloads while preserving SQLSTATE/useful identifiers.

## Safety boundary

Only `ValidatedSQL` produced by `validate_sql` reaches the executor; raw model
SQL is never executed. The guardrail engine rejects non-SELECT/stacked/catalog/
PII/forbidden-function SQL and serializes the final LIMIT-rewritten AST, with
both sqlglot and pglast verifying the parse cross-check and final output. The
`ask_readonly` PostgreSQL role remains the authoritative DB-side boundary.
Glossary conformance runs inside the same `VALIDATE` state as guardrail
validation (one `VALIDATE` transition per generation attempt) and can trigger
the bounded `POLICY_SCOPE` repair path. The M6 cost gate plans only
guardrail-validated SQL with read-only, non-`ANALYZE` `EXPLAIN (FORMAT JSON)`
and rolls back unconditionally; Yellow plans still execute normally with
warnings and no reduced timeout. The M7 grounded presenter verifies every
numeric claim in the summary against execution rows; ungrounded summaries are
replaced with a safe fallback and flagged. The `ask_readonly` PostgreSQL role
remains the authoritative DB-side boundary. The 216-case corpus, Hypothesis
property fuzzing and `tests/integration/test_guardrail_sandbox.py` cover the
adversarial and end-to-end sandbox paths. Current local verification after M7:
**717 non-integration tests** pass with **54 integration tests deselected**;
**54 integration tests** pass on a Docker host with real PostgreSQL 16
testcontainers, `python -m themis_core.semantic.linter` passes, and ruff/mypy
(142 source files) are clean. The committed guardrail corpus still has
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
uv run python -m themis_core.semantic.linter
uv run pytest -m integration tests/integration/test_readonly_executor.py \
  tests/integration/test_guardrail_sandbox.py \
  tests/integration/test_schema_introspection.py \
  tests/integration/test_audit_persistence_replay.py \
  tests/integration/test_semantic_conformance_c2.py \
  tests/integration/test_cost_gate.py \
  tests/integration/test_presenter_api_e2e.py -q
uv run ruff format --check . && uv run ruff check . && uv run mypy
```
