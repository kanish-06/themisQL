# themisQL evaluation harness

Execution-based evaluation for the C0 baseline: validate gold SQL against the
seeded `analytics` views, run the production `themis_core.pipeline.run_c0` path,
compare result sets and write Markdown + JSONL reports.

## Current state (M1 Part B)

- `cases/m1_draft.yaml` has **12 dev cases**, all now `validation_status: validated`.
  Coverage: 3 single-table, 5 multi-join and 4 trap-dependent cases
  (integer cents + `stat_cd`, `is_test`, refund fan-out, UTC vs local date).
- **Gold validation:** every gold statement executed twice in independent
  read-only transactions against the seeded views and matched strictly both
  times (**12/12**).
- **C0 baseline (dev split, live Gemini endpoint, response cache enabled):**
  - strict accuracy: **10/12 (83.3%)**
  - lenient accuracy: **10/12 (83.3%)**
  - valid-SQL rate: **12/12 (100%)**
  - errors: **0**
  - latency: mean **3451.5 ms**, p50 **3809.9 ms**, p95 **6575.6 ms**
- Reports: [`reports/c0_baseline.md`](reports/c0_baseline.md) and
  [`reports/c0_baseline.jsonl`](reports/c0_baseline.jsonl).
- Mismatches are genuine over-filtering:
  `m1_orders_by_status` and `m1_shipping_cost_by_carrier_us` both add
  `is_test = false` even though those questions do not request a test-account
  exclusion.

## M5 semantic conformance and M6 cost-gate support

- `themis-eval baseline --config c0|c1|c2|c3` selects the pipeline preset: C0
  (`full_ddl`), C1 (`pruned`, no glossary), C2 (`pruned` + glossary, single
  shot), or C3 (`pruned` + glossary + bounded repair + cost gate). C1/C2/C3
  require `--app-database-url` or `APP_DATABASE_URL`; the baseline runner
  forwards `app_database_url` into `run_pipeline` so the pruned/glossary
  context builder, schema index, drift checks and retrieval `recall@k` are
  actually used. `--repair` remains the optional C0 bounded-repair preset, and
  `--repair-wall-clock-seconds` controls its cap.
- C3 label provenance is rendered as
  `C3 (pruned, glossary=on, repair=on, cost_gate=on)`. In C3 the read-only
  `EXPLAIN (FORMAT JSON)` cost gate runs once per validated attempt: Green passes,
  Yellow executes normally with structured warnings (no reduced timeout), and
  Red either repairs through the bounded `COST_RED` path with deterministic
  optimization hints or terminates in `REJECTED_COST`.
- `eval/tests/test_eval_cli.py` covers `--config c3` selection, the
  `APP_DATABASE_URL` requirement/fallback and C0 behavior; `test_baseline.py`
  covers the C3 label and report provenance. Use unique test module basenames
  under `eval/tests/` because pytest uses import-prepend mode.
- The M5 semantic linter checks that no question or normalized example SQL in
  `semantic/examples.yaml` overlaps `eval/cases/*.yaml`; run
  `uv run python -m themis_core.semantic.linter` from the repo root before
  changing examples or benchmark cases.
- No C1/C2/C3 live baseline report is recorded yet; the current reported numbers
  remain the C0 baseline above. Use C1/C2/C3 runs for ablations as described in
  `docs/PROGRESS.md`.

## Commands

Run from the repository root. The CLI reads `TARGET_DATABASE_URL`; the baseline
also needs `LLM_BASE_URL`, `LLM_API_KEY` and `LLM_MODEL`. A local `.env` is not
loaded automatically.

```bash
set -a; . ./.env; set +a
export TARGET_DATABASE_URL="postgresql://ask_readonly:${ASK_READONLY_PASSWORD}@127.0.0.1:${TARGET_DB_PORT:-5433}/themis_target"

# Execute every gold SQL twice; write only validation_status values back.
uv run themis-eval validate --cases eval/cases/m1_draft.yaml --write

# Run C0 and write both reports.
uv run themis-eval baseline --cases eval/cases/m1_draft.yaml --split dev \
  --markdown eval/reports/c0_baseline.md \
  --jsonl eval/reports/c0_baseline.jsonl
```

Useful options:

- `validate`: `--max-rows` (default `10000`; truncated gold results are invalid),
  `--target-database-url`, `--write` (omit it for a dry run).
- `baseline`: `--split dev|test`, `--config c0|c1|c2|c3`, `--app-database-url`
  (or `APP_DATABASE_URL` for C1/C2/C3), `--repair`,
  `--repair-wall-clock-seconds`, `--max-rows` (default `200`), `--cache-dir`
  (defaults to `THEMIS_LLM_CACHE_DIR` or `~/.cache/themisql/llm`), `--markdown`
  and `--jsonl`.

## Layout

```text
src/themis_eval/
  loader.py       # YAML case loading and validation
  models.py       # EvalCase / enums
  comparator.py   # strict + lenient result-set comparison
  validation.py   # two-run gold validation and line-preserving status updates
  baseline.py     # run_c0 execution, comparison, metrics, report writing
  cli.py          # themis-eval validate|baseline
  records.py      # CaseResult JSONL records
  report.py       # Markdown summary + provenance/metrics header
cases/            # benchmark YAML
reports/          # generated Markdown + JSONL artifacts
```

## Caveats

- C0 is a single temperature-0 run over 12 dev cases; no confidence intervals
  and no held-out test split yet.
- Predicted and gold SQL are guardrail-validated before the hardened executor
  runs them; gold validation passes its `10_000` row cap into LIMIT rewriting.
  M2 Steps 6–8 (adversarial corpus, property fuzzing and expanded sandbox
  integration tests) are complete. M5 C2 conformance is covered by unit tests
  and `tests/integration/test_semantic_conformance_c2.py`; that integration run
  requires a Docker daemon.
- C1/C2/C3 baselines need `APP_DATABASE_URL` pointing at the app database with
  the M4 schema index built; without it the pipeline falls back to full DDL for
  backwards-compatible fixtures and ablation results are not meaningful. C3
  also requires migration `003_cost_summary.sql` for audit persistence, and
  `--config c3` exits with status 2 if no app DSN is supplied.
- M6 cost-gate validation is covered by core unit tests and
  `tests/integration/test_cost_gate.py` (real target-db + app-db testcontainers);
  the integration run requires a Docker daemon.
- Current local checks after M6: **703 non-integration tests passed** (52
  deselected), **52 integration tests passed** on a Docker host, ruff
  format/check clean and mypy clean (134 source files). No live C3 baseline has
  been run yet; provider credentials and the LLM response cache remain local.
- The provider accepted JSON-schema `response_format` with `strict: true`
  (`gemini-3.1-flash-lite`, `generativelanguage.googleapis.com`), so no graceful
  schema downgrade is built in. If a provider rejects the schema with HTTP 400,
  stop and report the exact payload rather than silently weakening validation.
- `LLMResponse` has no token-usage fields, so `input_tokens`/`output_tokens`
  remain `null`.
- Validation and baseline reports are local artifacts; provider credentials and
  the LLM response cache must never be committed.
