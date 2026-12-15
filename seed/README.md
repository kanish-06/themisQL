# themisQL seed package

See [`data_card.md`](data_card.md) for dataset semantics, traps, golden
aggregates and the seed v1 deferral list.

The generated `warehouse` tables and curated `analytics` views are defined in
`src/themis_seed/sql/`. Grants live in `infra/target-db/sql/30_analytics_grants.sql`
and are applied by the loader after the views are recreated.

## Run locally

From the repository root, with `TARGET_DATABASE_URL` pointing at the target
database as its owner/admin (not `ask_readonly`):

```bash
uv run python -m themis_seed --preset small
```

The command prints row counts only; it never prints the connection URL. It drops
and recreates `warehouse` and `analytics`, loads the preset with `COPY`, applies
views and grants, and runs `ANALYZE`.

Environment overrides:

- `TARGET_DATABASE_URL`: admin connection URL used when `--database-url` is omitted.
- `THEMIS_ANALYTICS_GRANTS_SQL`: path to `30_analytics_grants.sql`
  (default: `infra/target-db/sql/30_analytics_grants.sql`).
