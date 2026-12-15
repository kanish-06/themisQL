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
- `baseline`: `--split dev|test`, `--max-rows` (default `200`), `--cache-dir`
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
  integration tests) are still pending, so keep local-only usage until that
  checkpoint is complete.
- The provider accepted JSON-schema `response_format` with `strict: true`
  (`gemini-3.1-flash-lite`, `generativelanguage.googleapis.com`), so no graceful
  schema downgrade is built in. If a provider rejects the schema with HTTP 400,
  stop and report the exact payload rather than silently weakening validation.
- `LLMResponse` has no token-usage fields, so `input_tokens`/`output_tokens`
  remain `null`.
- Validation and baseline reports are local artifacts; provider credentials and
  the LLM response cache must never be committed.
