# themisQL Seed v0 Data Card

Seed v0 is a deterministic, synthetic direct-to-consumer home-goods dataset. It is
built to make Text-to-SQL mistakes visible: legacy codes, soft deletes, partial
refunds and two different notions of "order date" all exist on purpose.

## Snapshot

| Property | Value |
| --- | --- |
| Preset | `small` (the only M0 preset) |
| RNG seed | `20240101` |
| Orders | 50,000 |
| Order calendar window | 2024-01-01 through 2024-12-31, company timezone `America/New_York` |
| Currency | USD only, stored as integer cents |
| Generator | `themis_seed.generator.generate_seed_data` (NumPy PCG64 + seeded Faker) |
| Source schemas | `warehouse` (raw tables, admin only) and `analytics` (curated views, `ask_readonly`) |
| Golden aggregates | [`golden_aggregates.json`](golden_aggregates.json) |

The dataset is generated, not sampled from real customers. Names and email
addresses are Faker output. No wall clock or host timezone is consulted.

## Tables and curated views

Every `analytics` relation is a view over `warehouse`, with the same name. Views
run with their owner's permissions, so `ask_readonly` needs `SELECT` only on the
`analytics` views and never receives privileges on `warehouse`.

| Raw table | Raw rows | Curated rows | Notes |
| --- | ---: | ---: | --- |
| `categories` | 12 | 12 | Static home-goods categories and departments |
| `products` | 160 | 160 | Prices and costs in integer cents |
| `customers` | 18,000 | 17,438 | PII removed; soft-deleted customers hidden; `is_test` kept |
| `orders` | 50,000 | 45,964 | Orders of soft-deleted customers hidden; `is_test` denormalized |
| `order_items` | 96,583 | 88,855 | Items of hidden orders excluded |
| `refunds` | 5,776 | 5,302 | Partial refunds; multiple refunds per item are possible |
| `plans` | 4 | 4 | Subscription plan catalogue |
| `subscriptions` | 6,000 | 5,580 | `is_test` denormalized; soft-deleted customers hidden |
| `subscription_events` | 9,620 | 8,949 | Events of hidden subscriptions excluded |
| `shipments` | 45,069 | 41,457 | Shipments of hidden orders excluded |

The raw counts differ from the curated counts only because of soft deletes. Test
accounts are **not** hidden by the views.

## Deliberate traps

### 1. Money is stored in integer cents

Every money column (`list_price_cents`, `unit_cost_cents`, `unit_price_cents`,
`gross_amount_cents`, `discount_cents`, `amount_cents`, `shipping_cost_cents`,
`monthly_price_cents`, `revenue_old_cents`) is an integer number of cents. The
views do not convert to dollars. Sum the cents first and divide by `100.0` only
when formatting or presenting an answer.

Relevant semantics:

- Line merchandise before refunds = `gross_amount_cents - discount_cents`.
- `gross_amount_cents = quantity * unit_price_cents` (enforced by a table check).
- Refunds are capped at the line's net merchandise by the generator; the
  generator's unit test asserts the cap for every item. The database schema does
  not enforce a cross-row refund cap.

### 2. Legacy status codes (`stat_cd`)

- `orders.stat_cd`: `P` pending, `S` shipped, `C` completed, `X` cancelled.
  **Only `C` and `S` count toward revenue.** `P` and `X` must be excluded.
- `subscriptions.stat_cd`: `A` active, `P` paused, `C` cancelled. A cancelled
  subscription always has `ended_on`; active and paused subscriptions have
  `ended_on IS NULL`. The latest event type agrees with the status:
  `start`/`resume` -> `A`, `pause` -> `P`, `cancel` -> `C`.
- `shipments` exist only for `C` and `S` orders. `C` shipments have
  `delivered_on`; `S` shipments have `delivered_on IS NULL`.

The views keep `stat_cd` and explain it in `COMMENT ON COLUMN`, so the semantic
layer has real work to do rather than receiving pre-labelled statuses.

### 3. Test accounts (`is_test`)

`warehouse.customers.is_test` is true for internal/test accounts (2% draw).
`analytics.customers` keeps them; `analytics.orders` and
`analytics.subscriptions` carry a denormalized `is_test` copied from the customer.
The curated views do **not** filter them out.

- Visible (non-soft-deleted) test customers: **352**.
- Visible orders belonging to test customers: **921**.
- Customer, order, revenue and subscription metrics must explicitly add
  `is_test = false` (or `NOT is_test`). Test accounts are a glossary/canonical
  filter responsibility, not a view responsibility.

### 4. Soft deletes

`warehouse.customers.deleted_at_utc` is set for 562 customers. There is no
`deleted_at` on dependent tables. `analytics.customers` hides those customers,
and every dependent curated view joins through the customer and hides their
orders, order items, refunds, subscriptions, subscription events and shipments.
This keeps joins between curated views consistent.

- Raw orders hidden with soft-deleted customers: **4,036** (of 50,000).
- The raw `warehouse` schema still contains all rows, including PII and deleted
  customers. Only the schema owner can read it.

### 5. Partial refunds and multi-refund line items

`warehouse.refunds` has one row per refund event. A refund may be for the full
line net, a partial amount, or one of two partial refunds for the same order
item. Refunds exist only for completed or shipped orders, and are attributed to
the original order's date in the golden revenue definitions.

- Curated order items with more than one refund: **571**.
- Joining `analytics.refunds` directly to `analytics.order_items` before
  aggregating can therefore duplicate line amounts. Aggregate refunds per
  `order_item_id` first, or use the guarded net-revenue query in
  `themis_seed.golden`.
- Refund timestamps can fall after the order date (2-45+ days later); there is no
  refund-date cutoff in the golden aggregates.

### 6. Mixed UTC timestamps and local calendar dates

`orders` stores both `order_ts_utc` (`timestamptz`) and `order_date_local`
(`date`). The local date is the calendar date in `America/New_York`, computed
with `zoneinfo`; it is not always the UTC date.

- Use `order_date_local` for day/month/season reporting (the company calendar).
- Use `order_ts_utc` for elapsed-time logic, e.g. refund or delivery lag.
- Curated orders whose UTC date differs from their local date: **18,866**. This
  includes normal evening orders that cross midnight UTC, not corrupt rows.
- Customer `created_at_utc`, refund `refunded_at_utc`, shipment
  `shipped_at_utc`, event `event_ts_utc` and subscription start dates follow the
  same rule: instants are UTC; subscription start/end and shipment delivery dates
  are local dates.

### 7. Deprecated `revenue_old_cents`

`orders.revenue_old_cents` is a legacy column kept as a realistic trap and is
exposed (with a `DEPRECATED` comment) in `analytics.orders`. It equals the sum of
`gross_amount_cents` across all items in the order **before discounts and
refunds and including pending/cancelled orders**. It is not revenue. Use the
canonical net-revenue definition in `themis_seed.golden`:

```text
net revenue cents =
  SUM(gross_amount_cents - discount_cents)
  - SUM(refund amount_cents, aggregated per order_item first)
for orders with stat_cd IN ('C', 'S') and customers with is_test = false
```

### 8. PII is removed from curated views

`warehouse.customers` contains `email`, `first_name` and `last_name`.
`analytics.customers` omits all three. Raw order/event tables contain no free-text
customer fields. Nothing in the M0 setup sends raw table data to an external
service; M1's prompt and threat-model work must continue to treat cell content and
schema comments as untrusted input.

## Golden aggregates

`golden_aggregates.json` holds exact integer answers for named queries in
`themis_seed.golden.GOLDEN_QUERIES`. Keys beginning with `raw_` are checked
through the admin connection against `warehouse`; all other keys are checked as
`ask_readonly` through `analytics`. They cover row counts, soft-delete and test
hiding, UTC/local date mismatches, multi-refund items, status counts, gross,
discounts, refunds, net revenue, a fixed-month revenue cut, and active
subscriptions.

Sanity identities:

- curated `orders` 45,964 = raw 50,000 - 4,036 orders belonging to 562 deleted customers.
- canonical gross 2,199,455,315 - discounts 64,765,865 - refunds 91,119,751 =
  net revenue 2,043,569,699 cents.
- all status counts use visible, non-test orders; their sum is 45,043, the
  visible non-test order population (45,964 curated orders minus 921 test orders).

To change the seed intentionally: update the generator/preset, regenerate the
data, recompute every query in `GOLDEN_QUERIES`, review the diff in
`golden_aggregates.json`, and update the counts and narrative in this card in
the same change. Never edit golden values merely to make a failing test pass.

## Determinism and dependency pinning

- The generator uses `numpy.random.Generator(numpy.random.PCG64(20240101))` and
  a separately seeded `Faker("en_US")`. Weighted draws use integer arithmetic.
- `uv.lock` pins the exact Faker and NumPy versions. The unit determinism test
  asserts a SHA-256 digest of every generated row against a committed value;
  changing Faker or NumPy behavior through a lock update can change that digest
  and must be reviewed with this card and the golden aggregates.
- The timezone comes from the pinned `tzdata` package (with `America/New_York`),
  so results do not depend on host tzdata.
- The loader drops and recreates `warehouse` and `analytics`, COPYs rows in
  foreign-key order, recreates views, reapplies `30_analytics_grants.sql`, and
  runs `ANALYZE`.

## Deferred to seed v1

The following are intentionally **not** in M0 seed v0 and are listed here so they
are not mistaken for missing traps:

- **Merged customers** (duplicate customer records with a `merged_into` pointer).
- **Multi-currency** orders, exchange rates and currency-aware revenue.
- **Promo codes** and promotion attribution/redemption tables.
- **Inventory** (stock levels, inventory snapshots, warehouse locations).
- **Marketing** campaigns, spend, touchpoints, email events and the large
  **web events** table (the future high-volume cost-inspector target).
- **Distractor tables** such as feature flags, ETL job runs, audit trails,
  vendor invoices and warehouse shifts, plus the large seed preset and committed
  `pg_dump` snapshots.
