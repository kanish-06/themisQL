"""Command-line entrypoint: ``python -m themis_seed`` / ``themis-seed``."""

from __future__ import annotations

import argparse
import os
from collections.abc import Sequence
from pathlib import Path

from .generator import Row, generate_seed_data
from .loader import apply_seed
from .presets import PRESETS

DEFAULT_GRANTS_SQL = Path("infra/target-db/sql/30_analytics_grants.sql")


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="themis-seed",
        description="Generate and load a deterministic themisQL target database.",
    )
    parser.add_argument("--preset", choices=sorted(PRESETS), default="small")
    parser.add_argument(
        "--database-url",
        default=os.environ.get("TARGET_DATABASE_URL"),
        help="Admin connection URL (defaults to TARGET_DATABASE_URL).",
    )
    parser.add_argument(
        "--grants-sql",
        default=os.environ.get("THEMIS_ANALYTICS_GRANTS_SQL", str(DEFAULT_GRANTS_SQL)),
        help="Path to 30_analytics_grants.sql.",
    )
    return parser


def _summary(rows: Sequence[Row]) -> str:
    return f"{len(rows):,}"


def main(argv: Sequence[str] | None = None) -> int:
    parser = _parser()
    args = parser.parse_args(argv)
    if not args.database_url:
        parser.error("--database-url or TARGET_DATABASE_URL is required")
    grants_sql_path = Path(args.grants_sql)
    if not grants_sql_path.is_file():
        parser.error(f"grants SQL file not found: {grants_sql_path}")

    preset = PRESETS[args.preset]
    data = generate_seed_data(preset)
    apply_seed(str(args.database_url), data, grants_sql_path)

    print(
        "Seeded preset "
        f"'{preset.name}': {_summary(data.orders)} orders, "
        f"{_summary(data.customers)} customers, {_summary(data.order_items)} order items, "
        f"{_summary(data.refunds)} refunds, {_summary(data.subscriptions)} subscriptions."
    )
    return 0
