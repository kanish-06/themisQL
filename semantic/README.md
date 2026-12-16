# themisQL semantic layer

Versioned semantic catalogs and validation tooling introduced in M5.

## Contents

- **`glossary.yaml`** — 7 certified metrics (`revenue`, `net_revenue`,
  `active_customers`, `aov`, `refund_rate`, `delivered_orders`,
  `active_subscriptions`), 6 dimensions (`channel`, `country`, `category`,
  `month`, `plan`, `department`), global time/fiscal-year rules and default
  exclusions. Metric records use the implemented schema fields: `expression`,
  `requires.tables`/`requires.joins`, `canonical_filters`, `time_column`,
  `allowed_dimensions`, `caveats`, `ambiguity`, and per-metric examples.
- **`tables.yaml`** — 10 curated `analytics` views, each with an explicit
  `columns` list, `join_keys`, grain, business description, PII declaration and
  default exclusions. Column names match the seeded `analytics` schema
  (`customers.acquisition_channel`, `orders.order_ts_utc`,
  `subscriptions.started_on`, `categories.department`, ...).
- **`examples.yaml`** — 10 curated few-shot NL-to-SQL examples keyed to metrics
  and entities. Questions and normalized SQL are kept disjoint from
  `eval/cases/*.yaml` to prevent benchmark leakage.

All three files are loaded and Pydantic-validated by
`themis_core.semantic.loader`; `themis_core.semantic.resolver` resolves
questions to structured metric/entity bindings, and
`themis_core.semantic.conformance` checks generated SQL against bound metric
rules (surfacing violations as `POLICY_SCOPE` failures for bounded repair).

## Lint command

Run from the repository root:

```bash
uv run python -m themis_core.semantic.linter
```

The command validates catalog schemas, parses every SQL expression/filter/
exclusion/join/dimension/example with sqlglot's PostgreSQL dialect, verifies
table/column references against `tables.yaml`, and checks zero question or
normalized-SQL overlap with `eval/cases/*.yaml`:

```text
semantic lint passed: 3 catalogs, 10 examples, 12 eval cases checked
```

Options:

- `--semantic-dir DIR` — directory containing the three default YAML files.
- `--glossary FILE`, `--tables FILE`, `--examples FILE` — per-file overrides.
- `--eval-cases-dir DIR` — directory of benchmark case YAML files.
- `--db-url DSN` — also validate references against the live `analytics` schema
  via a `SchemaSnapshot` (introspects with a read-only connection).
- `--check-db` — use `TARGET_DATABASE_URL` when `--db-url` is omitted.

Exit status is `0` when lint passes (warnings allowed) and `1` when any error
is reported. Python callers can use `lint_semantic(...)` and inspect
`LintReport` (`ok`, `errors`, `warnings`, counters) or call
`raise_for_errors()`.
