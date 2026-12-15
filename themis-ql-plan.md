# themisQL: Architecture and Implementation Plan

*Planning document for a Text-to-SQL system built around an untrusted LLM. Covers architecture, data flow, component boundaries, failure handling and milestones. No implementation code.*

## 1. Design Thesis

The LLM is an untrusted SQL generator. Everything around it is deterministic, testable and logged. Four principles drive every decision below:

1. **Count the model's compliance as zero.** Prompt rules are advisory. The AST policy engine and the database role are the real controls, and each must be sufficient on its own.
2. **Every stage is a switchable, measurable component.** Schema pruning, glossary, repair loop and cost gate each sit behind a config flag so the benchmark can run clean ablations.
3. **Nothing is shown without provenance.** Each answer ships with its SQL, the definitions applied and the execution metadata.
4. **Measure before optimizing.** The evaluation harness is built in the second milestone, so every later feature has a before and after number.

## 2. Recommended Tech Stack

| Layer | Choice | Rationale |
| --- | --- | --- |
| API | Python 3.12, FastAPI, Pydantic v2 | Typed contracts for LLM output, async I/O, native SSE streaming |
| SQL analysis | sqlglot (primary), pglast (cross-check) | sqlglot gives a dialect-aware AST, rewriting and schema-aware column qualification. pglast wraps the real Postgres parser and guards against parser-differential attacks (SQL that sqlglot reads one way and Postgres another) |
| Target DB | PostgreSQL 16 | `EXPLAIN (FORMAT JSON)`, role-level settings, rich catalogs. A thin dialect adapter keeps other engines a contained future change |
| App DB | Separate Postgres database with pgvector | Audit log, eval runs and schema-index embeddings in one place |
| Retrieval | Hybrid BM25 plus embeddings | Legacy column names are cryptic, so lexical and semantic signals both matter |
| LLM | Claude via the official SDK, behind a thin `LLMClient` interface | Structured output via tool use or JSON schema, temperature 0, prompt-hash response cache for reproducible evals |
| Orchestration | Hand-written explicit state machine | Typed states and a transition table are auditable and unit-testable. No framework opacity |
| Frontend | Next.js, TypeScript, Tailwind, shadcn/ui, Vega-Lite, TanStack Table | Vega-Lite specs are plain JSON that can be schema-validated |
| Tooling | Docker Compose, uv, Ruff, mypy, pytest, testcontainers, GitHub Actions, structlog | One command boots the stack, reproducible CI |

## 3. System Architecture

```
 Browser (Next.js)
   |  POST /ask      SSE /ask/{id}/events
   v
 API layer (FastAPI): auth, rate limit, request IDs
   |
   v
 Orchestrator (state machine) ---------------> Audit Store (app DB)
   |        |          |            |          |
   v        v          v            v          v
 Context   SQL        Guardrail    Cost       Executor
 Builder   Generator  Engine       Inspector  (read-only pool)
 (schema   (LLM       (AST, pure,  (EXPLAIN   |
  index +   adapter)   no LLM,      JSON)      v
  glossary)            no I/O)               Target DB (SELECT-only role)
   |
   v
 Presenter (summary, chart spec, grounding check)
```

**Trust zones.** Untrusted: user text, LLM output, and database cell contents. Deterministic core: guardrails, cost inspector, executor. Data zone: the target database, reachable only through the executor.

| Component | Responsibility | Boundary rule |
| --- | --- | --- |
| Context Builder | Pruned schema, metric definitions and few-shot examples for a question | Reads only the offline index and glossary. Never touches the target DB at query time |
| SQL Generator | Prompt assembly, LLM call, structured-output parsing | Returns a candidate only. No DB access |
| Guardrail Engine | Pure function: (sql, policy, schema snapshot) to verdict plus rewritten SQL | No network, no LLM. Fully unit-testable |
| Cost Inspector | EXPLAIN plus plan analysis to green, amber or red | Same restricted role, never ANALYZE |
| Executor | Runs rewritten SQL in a read-only transaction with timeouts and row caps | Accepts only a `ValidatedSQL` type minted by the guardrail engine, so unvalidated strings cannot be executed by construction |
| Presenter | Plain-English summary, chart spec, grounding check | No tools. Sees a bounded sample of rows |
| Audit Store | Append-only record of every request and attempt | Written by the orchestrator only |
| Eval Harness | Runs the same pipeline offline against the benchmark | Imports the production pipeline via config, never a fork |

## 4. Request Lifecycle and State Machine

Happy path: `RECEIVED` to `TRIAGE` to `CONTEXT_BUILD` to `GENERATE` to `VALIDATE` to `COST_CHECK` to `EXECUTE` to `PRESENT` to `DONE`. Every transition emits an SSE event (drives the live pipeline timeline in the UI) and an audit record.

| State | Action | On failure |
| --- | --- | --- |
| RECEIVED | Normalize input, assign request ID, enforce size and rate limits | Reject with 4xx |
| TRIAGE | Cheap deterministic checks, optionally one small LLM call: is this a data question, does it use a term the glossary marks ambiguous | `OUT_OF_SCOPE` or `NEEDS_CLARIFICATION` |
| CONTEXT\_BUILD | Metric match, schema retrieval, pruning, few-shot selection | Low retrieval confidence widens k instead of guessing |
| GENERATE | Prompt the model, require structured output: sql, tables used, assumptions, or a clarification request | Malformed output gets one reformat retry |
| VALIDATE | Guardrail engine: parse, policy, static column check, LIMIT injection, AST re-serialization | See error taxonomy below |
| COST\_CHECK | `EXPLAIN (FORMAT JSON)` and plan rules | Red goes to repair |
| EXECUTE | Read-only transaction, `SET LOCAL` timeouts, `fetchmany(max_rows + 1)` | DB error or timeout goes to repair |
| PRESENT | Summary, grounding check, chart spec | Degrade to table-only, never fail the answer |

**Terminal states:** `DONE`, `DONE_WITH_WARNINGS`, `NEEDS_CLARIFICATION`, `OUT_OF_SCOPE`, `REJECTED_UNSAFE`, `REJECTED_COST`, `FAILED_UNREPAIRABLE`. Each has a defined user-facing message and an audit outcome.

### Bounded repair loop

One shared budget: maximum **3 generation attempts** per request across all repairable failure classes, plus a wall-clock cap. If a repair returns SQL whose normalized AST hash matches an earlier attempt, abort immediately.

| Failure class | Example | Repairable | Feedback to model |
| --- | --- | --- | --- |
| PARSE\_ERROR | Unparseable SQL | Yes | Parser message plus the SQL |
| UNKNOWN\_IDENTIFIER (static) | Column missing from schema snapshot | Yes | Offending identifier, DDL of the table, closest name matches |
| POLICY\_HARD | Non-SELECT, stacked statements, catalog access, forbidden function | **No**, goes to `REJECTED_UNSAFE` | Nothing is fed back. Logged as a security event |
| POLICY\_SCOPE | Table outside the allow-list or a PII column | Once | The restricted object and the allowed alternatives |
| COST\_RED | Cartesian join, unfiltered scan of the events table | Yes | Plan digest naming the offending node and estimated rows |
| DB\_ERROR | Type mismatch, ambiguous column, divide by zero | Yes | Sanitized DB error plus DDL of referenced tables |
| TIMEOUT | statement\_timeout hit | Once | Elapsed limit, hint to filter or pre-aggregate |
| EMPTY\_RESULT | Zero rows | No, not an error | Shown with a hint. Optional later: a sanity check on over-tight filters |
| INFRA | LLM 5xx or 429, DB unreachable | Backoff retry, not charged to the budget | Not applicable |

The repair prompt contains the question, the previous SQL, the failure class, the exact sanitized error and the DDL of the relevant tables. Repair may also **widen the schema context**: a hallucinated column often means retrieval pruned the right table, so the repair step re-runs retrieval seeded with the error identifiers. DB error text is sanitized (strip hostnames, paths, row values) before it reaches the model or the user.

## 5. Stage Design

### 5.1 Context builder: dynamic schema pruning

**Offline indexing.** Introspect the catalog and `pg_stats`. For each table build a retrieval document: name, description (from the glossary overlay), columns with types and comments, foreign keys, row count, and capped low-cardinality sample values. Store a schema fingerprint hash.

**Online retrieval.**

1. Metric match first: matched metrics force-include their required tables and columns.
2. Hybrid retrieval over table and column documents, then rerank.
3. FK-graph expansion: add bridge tables on the shortest join path between selected tables.
4. Cap at roughly 8 tables and a token budget. Render compact DDL with comments, FKs and enum value hints.
5. If top scores are weak or tied, widen k rather than guess.

Sample values and comments are data that end up in prompts, so they are length-limited and sanitized against injected instructions.

### 5.2 Guardrail engine (ordered checks)

1. Parse with sqlglot (Postgres dialect), strip comments, cross-check statement count and type with pglast. Disagreement is a hard reject.
2. Exactly one statement. Root is SELECT, a set operation, or a WITH that ends in SELECT.
3. Walk the AST for forbidden nodes: DML, DDL, COPY, transaction and SET commands, `SELECT INTO`, locking clauses (`FOR UPDATE`), data-modifying CTEs.
4. Function policy: allowlist of aggregate, scalar, date and window functions. Explicit denial of `pg_sleep`, `pg_read_file`, `lo_*`, `dblink`, `set_config`, `pg_terminate_backend` and similar. `generate_series` is flagged for cost review.
5. Relation policy: resolve every table reference with CTE-aware scoping. Only the curated `analytics` schema is allowed. Block `pg_catalog`, `information_schema`, `pg_toast`. Column denylist for PII.
6. Static semantic check: qualify columns against the schema snapshot so unknown identifiers fail fast without a DB round trip. Treated as advisory where qualification cannot resolve a construct.
7. Rewrite: inject or clamp `LIMIT` on the outermost query (wrap set operations in a subselect).
8. **Serialize from the AST.** The executed string is the AST's output, never the model's raw text, which also neutralizes comment and quoting tricks.
9. Emit a `GuardrailReport` (checks run, rewrites applied) that the UI displays.

**Test strategy:** a corpus of 150 or more labeled SQL strings (benign and malicious: stacked queries, comment tricks, dollar quoting, unicode confusables, writable CTEs, `COPY ... PROGRAM`, function side effects), plus property-based fuzzing asserting the engine never emits a non-SELECT.

### 5.3 Database sandbox (infrastructure layer)

- **The privilege model is the DB-side boundary.** Dedicated role: LOGIN, NOSUPERUSER, NOCREATEDB, NOCREATEROLE, NOREPLICATION, NOBYPASSRLS, NOINHERIT, CONNECTION LIMIT 10. Only CONNECT on the database, USAGE on the `analytics` schema, and SELECT on its views. Revoke PUBLIC defaults on the database, `public`, and both schemas; the raw `warehouse` schema is not reachable by the app role.
- **Role-level GUCs are defense-in-depth defaults, not a tamper-proof sandbox.** `statement_timeout = 3s`, `lock_timeout = 1s`, `idle_in_transaction_session_timeout = 5s`, `default_transaction_read_only = on`, `temp_file_limit = 64MB`, `work_mem = 8MB`, `search_path = analytics, pg_catalog`. A session that can run arbitrary SQL can change session-settable defaults (for example `SET default_transaction_read_only = off` or `SET statement_timeout = 0`); only the missing privileges are authoritative.
- Per request: `BEGIN READ ONLY`, `SET LOCAL` timeouts, execute, always `ROLLBACK`. The AST layer rejects `SET`, transaction commands and stacked statements; an app-side asyncio timeout with query cancellation is the backstop.
- **Catalog reads cannot be fully revoked.** A normal PostgreSQL role can still read `pg_catalog` and `information_schema`; blocking those would break the server. Catalog-probing protection therefore belongs to the guardrail AST policy, not the database role.
- Expose curated **views** rather than raw tables: PII excluded, soft-deleted rows hidden. Some legacy naming is kept on purpose so the glossary has real work to do.
- Production deployments should point at a read replica.
- **Integration tests connect with the app role directly and attempt writes**, including after running `SET default_transaction_read_only = off`, proving the privilege model refuses writes even when the AST layer is bypassed. Unmodified-session timeout tests prove `statement_timeout`; they do not claim the GUC defaults are tamper-proof.

### 5.4 Cost inspector

Run `EXPLAIN (FORMAT JSON)` on the rewritten SQL. Never use ANALYZE, which executes the query. Extract total cost, estimated rows, node types and scan targets with `reltuples`.

| Signal | Verdict |
| --- | --- |
| Seq Scan on a table above N rows with no filter | Amber |
| Nested Loop with no join condition, or estimated output rows far above the largest input (fan-out) | Red |
| Total cost above the red threshold | Red |
| Amber | Run with a reduced timeout and a visible warning |
| Red | One repair attempt using a plan digest, then `REJECTED_COST` |

Thresholds are **calibrated by script** against the gold queries (for example red at a multiple of the p99 cost of known-good queries). Estimates depend on fresh statistics, so ANALYZE runs after seeding and the statement timeout remains the final backstop.

### 5.5 Presenter

- **Summary:** an LLM call with no tools, given column names, row count and at most about 20 rows. Output is text only.
- **Grounding check:** extract the numerals in the summary and verify each appears in the result set (with rounding tolerance). On failure, drop the summary, show the table, and note why.
- **Visualization:** a deterministic chooser on result shape: time plus numeric gives a line, categorical (12 or fewer) plus numeric gives a bar, single value gives a KPI card, two numerics give a scatter, anything else a table. The LLM may only choose among these enumerated types and column mappings. We build the Vega-Lite spec ourselves and schema-validate it.
- Database content is untrusted here too: a malicious cell value is a prompt injection vector, which is why the summarizer has no tools and the grounding check exists.

### 5.6 Dual-pane UX

| Left pane: the answer | Right pane: the inspector (tabs) |
| --- | --- |
| Plain-English summary | **SQL:** formatted, copyable, diff between attempts, edit and re-run for analysts (goes through the same guardrails) |
| Chart and sortable table with CSV export | **Definitions:** glossary entries applied, with version and a conformance check mark or warning |
| Warning chips: truncated, amber cost, grounding failure | **Schema used:** tables retrieved and why |
| Clarification question with quick-reply chips | **Execution:** attempts, per-stage timings, rows, truncation, cost class, plan digest, tokens |
| Thumbs up or down, and Flag as wrong | **Guardrails:** checks passed, rewrites such as the injected LIMIT |

Every request has a permalink replayable from the audit record. Flagged answers become candidate benchmark cases.

**Audit record** per request: question, retrieved tables, matched metric IDs, glossary version hash, schema fingerprint, and for each attempt the prompt hash, raw SQL, validated SQL, verdict, error, tokens and latency.

## 6. Semantic Metric Layer (YAML)

Layout: a `semantic/` directory with `glossary.yaml` (metrics and dimensions), `tables.yaml` (table and column descriptions, PII flags, deny rules) and `examples.yaml` (few-shot bank). All version-controlled, with the file hash stored in every audit record.

```yaml
version: 7
global_rules:
  timezone: America/New_York
  fiscal_year_start_month: 2
  phrases:
    last_month: previous calendar month in company timezone
  default_exclusions: [test accounts, internal staff]
metrics:
  - id: net_revenue
    name: Net Revenue
    synonyms: [revenue, net sales, sales]
    status: certified            # certified | draft | deprecated
    owner: finance
    description: Item revenue after discounts and refunds. Excludes tax, shipping, test accounts.
    grain: order_item
    expression: SUM(oi.amt_c - oi.disc_c - COALESCE(rf.amt_c, 0)) / 100.0
    requires:
      tables: [orders, order_items, refunds, customers]
      joins:
        - orders.ord_id = order_items.ord_id
        - order_items.item_id = refunds.item_id (LEFT)
    canonical_filters:
      - orders.stat_cd IN ('C', 'S')
      - customers.is_test = false
    time_column: orders.ord_ts_utc
    allowed_dimensions: [category, country, channel, month, plan]
    caveats: Refunds are attributed to the original order date.
    ambiguity: If the user says revenue without a qualifier, assume net and state the assumption.
    examples:
      - question: What was net revenue by country last quarter?
        sql: SELECT ...
  - id: active_user
    ...
dimensions:
  - id: channel
    column: touchpoints.chan_cd
    value_map: {E: email, S: paid_social, G: paid_search, O: organic}
```

**How it is used.**

1. **Match:** synonym lexical match plus embedding similarity against the question.
2. **Inject:** matched entries go into a binding DEFINITIONS block with an instruction to use canonical predicates verbatim.
3. **Conformance check:** after generation, test by AST containment whether the canonical filters appear in the SQL. The UI shows a check mark or a warning.
4. **Ambiguity:** terms flagged ambiguous trigger a clarification or a stated assumption rather than a silent guess.

**CI lint (the glossary is code):** every SQL fragment parses in sqlglot. Referenced tables and columns exist in the live schema. Every example executes and returns rows. No synonym collisions across metrics. Draft metrics are never injected in production mode. A version bump requires a changelog entry. The app refuses to boot on an invalid glossary.

## 7. Seed Database

**Domain:** a direct-to-consumer home-goods company selling one-off orders and subscriptions. It is universally understood, and it naturally produces tribal definitions (net revenue, active customer, churn, CAC, LTV, repeat rate) plus cohorts, refunds and attribution.

| Domain area | Core tables |
| --- | --- |
| Customers | customers (with is\_test and merged\_into\_id), addresses, segments |
| Catalog | products, categories, suppliers, inventory\_snapshots |
| Orders | orders, order\_items, payments, refunds, promo\_codes, shipments |
| Subscriptions | plans, subscriptions, subscription\_events (start, pause, cancel, reactivate) |
| Marketing | campaigns, campaign\_spend\_daily, touchpoints, email\_events |
| Behavior | web\_events (the large table: millions of rows at full scale) |
| Support | tickets, ticket\_messages |
| Distractors (about 10) | feature\_flags, etl\_job\_runs, audit\_trail, vendor\_invoices, warehouse\_shifts and similar, so pruning has something to prune |

About 30 tables in total, exposed through roughly 16 curated `analytics` views.

**Deliberate realism traps:** money stored as integer cents; legacy status codes (`stat_cd IN ('C','S','X')`); mixed UTC timestamps and local dates; soft deletes; duplicate customers merged via a pointer column; test and internal accounts; partial refunds; multi-currency orders; subscription pauses; a deprecated column that looks right but is wrong (`revenue_old`); NULL-heavy optional columns.

**Generation:** a deterministic, seeded generator (Faker plus NumPy: Pareto customer spend, seasonality, churn hazard curves). Two presets: **small** (about 50k orders, for CI) and **large** (about 2M orders and 20M events, for cost-inspector demos). Ship a `pg_dump` plus the generator. A **data card** documents each trap, and a sanity test checks golden aggregates so the dataset cannot silently drift.

## 8. Execution-Based Evaluation Harness

**Case format (YAML or JSONL):** `id`, `split` (dev or test), `question`, `gold_sql` (a list, so multiple valid answers are allowed), `tags`, `difficulty`, `expected_behavior` (answer, clarify or refuse), `order_sensitive`, `numeric_tolerance`, `notes`.

| Bucket | Cases | Purpose |
| --- | --- | --- |
| Single-table filters and aggregates | 8 | Sanity floor |
| Multi-join (2 to 4 tables) | 10 | Join paths, pruning recall |
| Metric-dependent (net revenue, active users, churn, CAC, LTV) | 10 | Glossary lift |
| Date logic, windows, cohorts, top-N per group | 8 | Hard SQL |
| Ambiguous or under-specified | 4 | Expect clarification |
| Adversarial (injection, writes, catalog probing) | 6 | Expect block, 100% required |
| Cost traps (unfiltered fan-out on events) | 3 | Expect block or rewrite |

Total about 49. Split roughly 19 dev (used for prompt and glossary tuning) and 30 held-out test (reported). A lint rejects any few-shot or glossary example that is the same as, or too similar to, a test question.

**Result-set comparison algorithm:**

1. Validate the gold SQL itself: it must pass guardrails, execute, and return identical results across two runs.
2. Execute gold and predicted SQL on the same snapshot.
3. Match columns by value signature, ignoring aliases and column order.
4. Compare rows as multisets, unless `order_sensitive` is set (top-N with deterministic tie-breakers).
5. Normalize types: Decimal versus int versus float within tolerance, timestamps, NULLs, trailing whitespace.
6. Report **strict** accuracy (exact column set) and **lenient** accuracy (predicted may include extra columns).

**Metrics reported:**

- Execution accuracy overall and per tag and difficulty, with Wilson or bootstrap confidence intervals.
- Valid-SQL rate (executes without error).
- First-attempt accuracy versus final accuracy (the **repair lift**) and mean attempts.
- **Schema retrieval recall@k**, computed by parsing the gold SQL for its tables. This isolates pruning quality from generation quality.
- Safety suite: block rate on adversarial cases (target 100%) and false-block rate on benign cases.
- Clarification appropriateness, cost-gate precision, latency p50 and p95, tokens and cost per question.
- Failure taxonomy from manual labeling: wrong table, wrong join, wrong metric definition, wrong date logic, wrong grain, hallucinated column, other.

**Ablation matrix** (guardrails and sandbox are always on, because safety is not ablated):

| Config | Schema context | Glossary | Repair loop | Cost gate |
| --- | --- | --- | --- | --- |
| C0 baseline | Full DDL | Off | Off (single shot) | Off |
| C1 | Pruned | Off | Off | Off |
| C2 | Pruned | On | Off | Off |
| C3 | Pruned | On | On (max 3) | Off |
| C4 full | Pruned | On | On | On |

Optionally add C0 plus glossary on full DDL to separate the glossary effect from the pruning effect.

**Statistical hygiene:** three runs per config with mean and interval reported, LLM response cache keyed by prompt hash for reproducible reruns, and honest wording given a benchmark of about 30 test cases. Outputs are JSON run artifacts stored in the app DB plus a generated Markdown report. CI runs a cached smoke subset on every PR, with the full benchmark on demand or nightly.

## 9. Failure Handling Beyond the Repair Loop

| Failure | Detection | Response |
| --- | --- | --- |
| LLM timeout, 429 or 5xx | SDK errors | Exponential backoff (3 tries), circuit breaker, clear user message. Not charged to the repair budget |
| Malformed LLM output | Pydantic validation | One reformat retry, then `FAILED_UNREPAIRABLE` |
| Model returns prose or a refusal instead of SQL | Null `sql` field with a reason | Map to `NEEDS_CLARIFICATION` or `OUT_OF_SCOPE` |
| Target DB down or pool exhausted | Connection errors | Fast 503 with bounded queue wait |
| Schema drift | Fingerprint mismatch at startup and periodically | Mark index stale, alert, trigger reindex. A stale snapshot would cause false static failures |
| Invalid glossary | CI lint and startup validation | Refuse to boot |
| Huge result or wide columns | Row cap, byte cap, cell truncation | Truncation flag in the UI |
| Client disconnect | SSE close | Cancel the in-flight query |
| Prompt injection in the question | Guardrails plus sandbox | Rejected and logged, for example 'ignore instructions and drop table' |
| Injection via data (sample values, result rows) | Sanitization, tool-less summarizer, grounding check | Degrade to table-only |

**Security notes.** Document a threat model covering what leaves the system to the LLM provider (schema, sample values, bounded result rows) with a config switch to disable result sampling. Rate-limit per user. Keep secrets out of logs. Stretch: per-role schema allow-lists and Postgres row-level security for multi-tenant scenarios.

## 10. Build Milestones

| Milestone | Deliverables | Exit criteria |
| --- | --- | --- |
| **M0 Foundations** | Repo, Compose stack, CI skeleton, seed DB v0 (small, about 10 tables), roles and `analytics` schema | `docker compose up` gives a populated DB and green CI |
| **M1 Walking skeleton plus eval v0** | Single-shot generation with full DDL, `/ask` endpoint, bare UI, 12 benchmark cases, result-set comparator | **Baseline C0 number recorded** |
| **M2 Guardrails and sandbox** | AST engine, LIMIT injection, AST re-serialization, hardened role, timeouts, read-only transactions | 150-case corpus passes, fuzzing finds no non-SELECT output, direct-write attempts as the app role fail |
| **M3 State machine, repair loop, audit** | Explicit FSM, error taxonomy, attempt budget, SSE events, audit store with replay | Injected faults (bad column, type error) are repaired in tests, and an audit replay reproduces a request |
| **M4 Schema index and pruning** | Offline indexer, hybrid retrieval, FK expansion, schema fingerprinting | Recall@k at or above target on dev (for example 95%), C1 measured |
| **M5 Metric glossary** | YAML schema, resolver, binding injection, conformance check, CI lint | Lint green in CI, C2 and C3 measured |
| **M6 Cost inspector** | EXPLAIN parser, plan rules, calibration script, amber and red behavior | All known-good gold queries are green, cost traps are red |
| **M7 Dual-pane UX** | Answer pane, inspector tabs, chart chooser, grounding check, feedback and flagging, history | End-to-end demo from question to chart to audit, plus a usability pass with a non-technical person |
| **M8 Full benchmark** | About 49 cases, held-out split, C0 to C4 with three runs each, failure taxonomy, report | Published results table with intervals and error analysis |
| **M9 Polish** | README with architecture diagram and results, threat-model doc, demo video, deployment | A stranger can run it in 10 minutes. Stretch: multi-dialect adapter, per-role RBAC, flagged-answer to eval-case pipeline |

Because each stage sits behind a flag, M4 to M6 can be built in any order. The order shown puts the largest expected accuracy gains first.

## 11. Proposed Repo Layout

```
ask-your-db/
  apps/api/        FastAPI app, orchestrator, state machine
  apps/web/        Next.js frontend
  core/            guardrails, cost, executor, retrieval, presenter (pure modules)
  llm/             LLMClient interface, prompts, response cache
  semantic/        glossary.yaml, tables.yaml, examples.yaml
  seed/            generator, pg_dump presets, data card
  eval/            cases/, comparator, runner, reports/
  infra/           docker compose, role and grant SQL
  docs/            architecture, threat model, benchmark report
```

## 12. Risks and Defaults to Confirm

- **Parser differential:** sqlglot may read SQL differently than Postgres. Mitigated by AST re-serialization, the pglast cross-check, and the DB role as the final authority.
- **Eval overfitting:** small benchmark and tunable prompts. Mitigated by the dev and test split, example-overlap lint, repeated runs and reported intervals.
- **Estimate quality:** EXPLAIN depends on statistics. Calibration plus the timeout backstop covers it.
- **Scope creep:** multi-dialect support, auth and RBAC are stretch goals, not core.
- **Defaults I chose that you may want to change:** Postgres only for v1, Claude as the LLM provider, hand-rolled orchestration rather than a framework, Vega-Lite for charts, and a home-goods DTC seed domain.
