"""Seed presets.

``small`` is the only preset implemented in M0 and is what Compose and CI load.
The generation window and RNG seed are fixed so the committed golden aggregates
stay stable across machines and runs.
"""

from dataclasses import dataclass
from datetime import date


@dataclass(frozen=True, slots=True)
class SeedPreset:
    """Parameters for one deterministic seed dataset."""

    name: str
    seed: int
    order_count: int
    customer_count: int
    product_count: int
    category_count: int
    subscription_count: int
    start_date: date
    end_date: date
    timezone: str


SMALL = SeedPreset(
    name="small",
    seed=20240101,
    order_count=50_000,
    customer_count=18_000,
    product_count=160,
    category_count=12,
    subscription_count=6_000,
    start_date=date(2024, 1, 1),
    end_date=date(2024, 12, 31),
    timezone="America/New_York",
)

PRESETS: dict[str, SeedPreset] = {"small": SMALL}
