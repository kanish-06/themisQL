"""Deterministic in-memory generation of the M0 home-goods dataset.

All randomness comes from one explicitly seeded NumPy PCG64 generator plus a
separately seeded Faker instance. The data window is fixed (no wall clock), and
all timezone conversions use the preset timezone. Faker and NumPy versions are
pinned by ``uv.lock``; the integration golden test is the drift tripwire.
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from hashlib import sha256
from zoneinfo import ZoneInfo

import numpy as np
import numpy.typing as npt
from faker import Faker

from .presets import SeedPreset

Row = tuple[object, ...]

CATEGORY_SPECS: tuple[tuple[str, str], ...] = (
    ("Cookware", "Kitchen"),
    ("Tableware", "Dining"),
    ("Bedding", "Bedding"),
    ("Bath", "Bath"),
    ("Wall Decor", "Decor"),
    ("Rugs", "Decor"),
    ("Storage Bins", "Storage"),
    ("Shelving", "Storage"),
    ("Lamps", "Lighting"),
    ("Patio", "Outdoor"),
    ("Garden", "Outdoor"),
    ("Cleaning Tools", "Kitchen"),
)

PLAN_SPECS: tuple[tuple[str, int], ...] = (
    ("Starter", 2_900),
    ("Plus", 4_900),
    ("Family", 7_900),
    ("Pro", 12_900),
)

ADJECTIVES: tuple[str, ...] = (
    "Artisan",
    "Cozy",
    "Everyday",
    "Handwoven",
    "Heritage",
    "Linen",
    "Minimal",
    "Modern",
    "Natural",
    "Oak",
    "Organic",
    "Rustic",
    "Sculpted",
    "Soft",
    "Stoneware",
    "Studio",
    "Textured",
    "Timeless",
    "Warm",
    "Woven",
)

DEPARTMENT_NOUNS: dict[str, tuple[str, ...]] = {
    "Kitchen": ("Saucepan", "Skillet", "Mug Set", "Utensil Set", "Cutting Board"),
    "Dining": ("Dinner Plates", "Serving Bowl", "Glassware Set", "Table Runner"),
    "Bedding": ("Duvet Cover", "Pillowcase Set", "Throw Blanket", "Sheet Set"),
    "Bath": ("Bath Towel", "Bath Mat", "Soap Dish", "Shower Curtain"),
    "Decor": ("Vase", "Wall Print", "Area Rug", "Runner Rug", "Candle Holder"),
    "Storage": ("Storage Basket", "Lidded Bin", "Canvas Bin", "Bookcase", "Wall Shelf"),
    "Lighting": ("Table Lamp", "Floor Lamp", "Pendant Light", "Night Light"),
    "Outdoor": ("Planter", "Patio Chair", "Garden Stool", "Herb Pot"),
}

COUNTRY_CODES: tuple[str, ...] = ("US", "CA", "GB", "AU", "DE", "FR")
COUNTRY_WEIGHTS: tuple[int, ...] = (72, 8, 8, 5, 4, 3)

CHANNELS: tuple[str, ...] = ("organic", "paid_search", "paid_social", "email", "referral")
CHANNEL_WEIGHTS: tuple[int, ...] = (35, 25, 20, 12, 8)

STATUS_CODES: tuple[str, ...] = ("P", "S", "C", "X")
STATUS_WEIGHTS: tuple[int, ...] = (3, 10, 80, 7)

ITEM_COUNT_WEIGHTS: tuple[int, ...] = (40, 35, 17, 8)

REFUND_REASONS: tuple[str, ...] = (
    "damaged",
    "changed_mind",
    "missing_parts",
    "late_delivery",
    "other",
)
REFUND_REASON_WEIGHTS: tuple[int, ...] = (25, 35, 15, 15, 10)

SUBSCRIPTION_STATUS_CODES: tuple[str, ...] = ("A", "P", "C")
SUBSCRIPTION_STATUS_WEIGHTS: tuple[int, ...] = (55, 10, 35)
PLAN_WEIGHTS: tuple[int, ...] = (40, 30, 20, 10)

HOUR_WEIGHTS: tuple[int, ...] = (
    1,
    1,
    1,
    1,
    1,
    1,
    2,
    3,
    5,
    7,
    8,
    8,
    8,
    7,
    7,
    7,
    8,
    9,
    10,
    11,
    12,
    16,
    22,
    18,
)

MONTH_WEIGHTS: dict[int, int] = {
    1: 82,
    2: 78,
    3: 86,
    4: 88,
    5: 92,
    6: 92,
    7: 94,
    8: 94,
    9: 96,
    10: 110,
    11: 152,
    12: 178,
}


@dataclass(frozen=True, slots=True)
class SeedData:
    """All rows for one generated snapshot, in COPY order."""

    categories: list[Row]
    products: list[Row]
    customers: list[Row]
    orders: list[Row]
    order_items: list[Row]
    refunds: list[Row]
    plans: list[Row]
    subscriptions: list[Row]
    subscription_events: list[Row]
    shipments: list[Row]


def _weighted_indices(
    rng: np.random.Generator, weights: Sequence[int], size: int
) -> npt.NDArray[np.int64]:
    """Draw ``size`` integer bucket indices without floating point arithmetic."""
    cumulative = np.cumsum(np.asarray(weights, dtype=np.int64))
    total = int(cumulative[-1])
    draws = rng.integers(0, total, size=size, dtype=np.int64)
    return np.asarray(np.searchsorted(cumulative, draws, side="right"), dtype=np.int64)


def _event_time(day: date, rng: np.random.Generator, tz: ZoneInfo) -> datetime:
    hour = int(rng.integers(9, 18))
    minute = int(rng.integers(0, 60))
    second = int(rng.integers(0, 60))
    local = datetime(day.year, day.month, day.day, hour, minute, second, tzinfo=tz)
    return local.astimezone(UTC)


def _generate_categories(preset: SeedPreset) -> list[Row]:
    if not 1 <= preset.category_count <= len(CATEGORY_SPECS):
        raise ValueError(f"category_count must be between 1 and {len(CATEGORY_SPECS)}")
    return [
        (index + 1, name, department)
        for index, (name, department) in enumerate(CATEGORY_SPECS[: preset.category_count])
    ]


def _generate_products(
    preset: SeedPreset,
    categories: list[Row],
    rng: np.random.Generator,
) -> tuple[list[Row], npt.NDArray[np.int64]]:
    if preset.product_count < 1:
        raise ValueError("product_count must be positive")

    category_weights = tuple(preset.category_count + 1 - i for i in range(preset.category_count))
    category_draws = _weighted_indices(rng, category_weights, preset.product_count)
    prices = np.empty(preset.product_count, dtype=np.int64)
    rows: list[Row] = []

    for index in range(preset.product_count):
        category_id = int(category_draws[index]) + 1
        department = categories[category_id - 1][2]
        if not isinstance(department, str) or department not in DEPARTMENT_NOUNS:
            raise ValueError(f"no product nouns configured for department {department!r}")
        nouns = DEPARTMENT_NOUNS[department]
        adjective = ADJECTIVES[int(rng.integers(0, len(ADJECTIVES)))]
        noun = nouns[int(rng.integers(0, len(nouns)))]
        price_cents = int(rng.integers(15, 401)) * 100 + 99
        unit_cost_cents = max(100, price_cents * int(rng.integers(35, 61)) // 100)
        launched_on = preset.start_date - timedelta(days=int(rng.integers(180, 1_461)))
        rows.append(
            (
                index + 1,
                f"SKU-{index + 1:05d}",
                f"{adjective} {noun}",
                category_id,
                price_cents,
                unit_cost_cents,
                launched_on,
            )
        )
        prices[index] = price_cents

    return rows, prices


def _generate_customers(
    preset: SeedPreset,
    fake: Faker,
    rng: np.random.Generator,
) -> list[Row]:
    if preset.customer_count < 1:
        raise ValueError("customer_count must be positive")

    count = preset.customer_count
    country_draws = _weighted_indices(rng, COUNTRY_WEIGHTS, count)
    channel_draws = _weighted_indices(rng, CHANNEL_WEIGHTS, count)
    test_draws = rng.integers(0, 100, size=count)
    delete_draws = rng.integers(0, 100, size=count)
    created_days = rng.integers(0, 730, size=count)
    created_seconds = rng.integers(0, 86_400, size=count)
    delete_days = rng.integers(30, 700, size=count)
    delete_seconds = rng.integers(0, 86_400, size=count)

    base_created = datetime(2022, 1, 1, tzinfo=UTC)
    rows: list[Row] = []
    for index in range(count):
        first_name = str(fake.first_name())
        last_name = str(fake.last_name())
        slug = re.sub(r"[^a-z0-9]+", "", f"{first_name}{last_name}".lower()) or "customer"
        domain = str(fake.free_email_domain())
        email = f"{slug}.{index + 1}@{domain}"
        created_at = base_created + timedelta(
            days=int(created_days[index]), seconds=int(created_seconds[index])
        )
        deleted_at: datetime | None = None
        if int(delete_draws[index]) < 3:
            deleted_at = created_at + timedelta(
                days=int(delete_days[index]), seconds=int(delete_seconds[index])
            )
        rows.append(
            (
                index + 1,
                email,
                first_name,
                last_name,
                COUNTRY_CODES[int(country_draws[index])],
                CHANNELS[int(channel_draws[index])],
                bool(int(test_draws[index]) < 2),
                created_at,
                deleted_at,
            )
        )
    return rows


def _generate_orders(
    preset: SeedPreset,
    product_prices: npt.NDArray[np.int64],
    tz: ZoneInfo,
    rng: np.random.Generator,
) -> tuple[list[Row], list[Row], list[Row], list[Row]]:
    if preset.order_count < 1:
        raise ValueError("order_count must be positive")

    order_count = preset.order_count
    day_count = (preset.end_date - preset.start_date).days + 1
    day_weights: list[int] = []
    for offset in range(day_count):
        day = preset.start_date + timedelta(days=offset)
        weekday_factor = 115 if day.weekday() >= 5 else 100
        day_weights.append(MONTH_WEIGHTS[day.month] * weekday_factor)

    day_draws = _weighted_indices(rng, day_weights, order_count)
    hour_draws = _weighted_indices(rng, HOUR_WEIGHTS, order_count)
    minute_draws = rng.integers(0, 60, size=order_count)
    second_draws = rng.integers(0, 60, size=order_count)
    status_draws = _weighted_indices(rng, STATUS_WEIGHTS, order_count)
    item_count_draws = _weighted_indices(rng, ITEM_COUNT_WEIGHTS, order_count)

    # Zipf customer popularity gives a deterministic Pareto-like spend concentration.
    customer_ids = np.minimum(rng.zipf(1.5, size=order_count), preset.customer_count)

    orders: list[Row] = []
    order_items: list[Row] = []
    refunds: list[Row] = []
    shipments: list[Row] = []

    for index in range(order_count):
        order_id = index + 1
        order_day = preset.start_date + timedelta(days=int(day_draws[index]))
        local_dt = datetime(
            order_day.year,
            order_day.month,
            order_day.day,
            int(hour_draws[index]),
            int(minute_draws[index]),
            int(second_draws[index]),
            tzinfo=tz,
        )
        order_ts_utc = local_dt.astimezone(UTC)
        order_date_local = local_dt.date()
        status = STATUS_CODES[int(status_draws[index])]
        customer_id = int(customer_ids[index])
        line_count = int(item_count_draws[index]) + 1
        legacy_order_gross = 0

        for _line in range(line_count):
            order_item_id = len(order_items) + 1
            product_id = int(rng.integers(1, preset.product_count + 1))
            unit_price_cents = int(product_prices[product_id - 1])
            quantity_draw = int(rng.integers(0, 100))
            if quantity_draw < 75:
                quantity = 1
            elif quantity_draw < 93:
                quantity = 2
            elif quantity_draw < 98:
                quantity = 3
            else:
                quantity = 4
            gross_amount_cents = unit_price_cents * quantity
            discount_draw = int(rng.integers(0, 100))
            if discount_draw < 70:
                discount_pct = 0
            elif discount_draw < 82:
                discount_pct = 5
            elif discount_draw < 92:
                discount_pct = 10
            elif discount_draw < 97:
                discount_pct = 15
            else:
                discount_pct = 20
            discount_cents = gross_amount_cents * discount_pct // 100
            order_items.append(
                (
                    order_item_id,
                    order_id,
                    product_id,
                    quantity,
                    unit_price_cents,
                    gross_amount_cents,
                    discount_cents,
                )
            )
            legacy_order_gross += gross_amount_cents

            if status in {"C", "S"}:
                refund_threshold = 65 if status == "C" else 20
                if int(rng.integers(0, 1_000)) < refund_threshold:
                    reason = REFUND_REASONS[
                        int(_weighted_indices(rng, REFUND_REASON_WEIGHTS, 1)[0])
                    ]
                    net_line = gross_amount_cents - discount_cents
                    first_refund_days = int(rng.integers(2, 46))
                    if int(rng.integers(0, 100)) < 35:
                        refund_amounts = [net_line]
                    else:
                        first_pct = int(rng.integers(20, 81))
                        first_amount = min(net_line, max(100, net_line * first_pct // 100))
                        refund_amounts = [first_amount]
                        remaining = net_line - first_amount
                        if remaining >= 100 and int(rng.integers(0, 100)) < 20:
                            second_pct = int(rng.integers(20, 81))
                            second_amount = min(remaining, max(100, remaining * second_pct // 100))
                            if second_amount > 0:
                                refund_amounts.append(second_amount)

                    for sequence, amount_cents in enumerate(refund_amounts):
                        refunded_at = order_ts_utc + timedelta(
                            days=first_refund_days + sequence * int(rng.integers(3, 15)),
                            hours=int(rng.integers(0, 24)),
                        )
                        refunds.append(
                            (
                                len(refunds) + 1,
                                order_item_id,
                                refunded_at,
                                amount_cents,
                                reason,
                            )
                        )

        orders.append(
            (
                order_id,
                customer_id,
                order_ts_utc,
                order_date_local,
                status,
                legacy_order_gross,
            )
        )

        if status in {"C", "S"}:
            shipped_at_utc = order_ts_utc + timedelta(
                days=int(rng.integers(1, 4)),
                hours=int(rng.integers(0, 24)),
            )
            carrier_draw = int(rng.integers(0, 100))
            if carrier_draw < 50:
                carrier = "UPS"
            elif carrier_draw < 80:
                carrier = "FedEx"
            elif carrier_draw < 95:
                carrier = "USPS"
            else:
                carrier = "DHL"
            cost_draw = int(rng.integers(0, 100))
            if cost_draw < 55:
                shipping_cost_cents = 0
            elif cost_draw < 75:
                shipping_cost_cents = 499
            elif cost_draw < 90:
                shipping_cost_cents = 699
            else:
                shipping_cost_cents = 899
            delivered_on: date | None = None
            if status == "C":
                delivered_on = shipped_at_utc.astimezone(tz).date() + timedelta(
                    days=int(rng.integers(2, 8))
                )
            shipments.append(
                (
                    len(shipments) + 1,
                    order_id,
                    carrier,
                    shipped_at_utc,
                    delivered_on,
                    shipping_cost_cents,
                )
            )

    return orders, order_items, refunds, shipments


def _generate_subscriptions(
    preset: SeedPreset,
    tz: ZoneInfo,
    rng: np.random.Generator,
) -> tuple[list[Row], list[Row], list[Row]]:
    count = preset.subscription_count
    if count < 0:
        raise ValueError("subscription_count cannot be negative")

    plans: list[Row] = [
        (index + 1, name, monthly_price_cents, True)
        for index, (name, monthly_price_cents) in enumerate(PLAN_SPECS)
    ]
    if count == 0:
        return plans, [], []

    earliest_start = date(2023, 1, 1)
    latest_start = preset.end_date - timedelta(days=92)
    if latest_start < earliest_start:
        raise ValueError("seed window is too short for subscription history")
    start_span = (latest_start - earliest_start).days
    customer_ids = np.minimum(rng.zipf(1.3, size=count), preset.customer_count)
    plan_draws = _weighted_indices(rng, PLAN_WEIGHTS, count)
    status_draws = _weighted_indices(rng, SUBSCRIPTION_STATUS_WEIGHTS, count)
    start_offsets = rng.integers(0, start_span + 1, size=count)

    subscriptions: list[Row] = []
    events: list[Row] = []

    def add_event(subscription_id: int, day: date, event_type: str) -> None:
        events.append(
            (
                len(events) + 1,
                subscription_id,
                _event_time(day, rng, tz),
                event_type,
            )
        )

    for index in range(count):
        subscription_id = index + 1
        customer_id = int(customer_ids[index])
        plan_index = int(plan_draws[index])
        plan_id = plan_index + 1
        monthly_price_cents = PLAN_SPECS[plan_index][1]
        started_on = earliest_start + timedelta(days=int(start_offsets[index]))
        status = SUBSCRIPTION_STATUS_CODES[int(status_draws[index])]
        ended_on: date | None = None

        add_event(subscription_id, started_on, "start")
        if status == "A":
            if int(rng.integers(0, 100)) < 15:
                pause_day = started_on + timedelta(days=int(rng.integers(30, 61)))
                resume_day = pause_day + timedelta(days=int(rng.integers(10, 31)))
                add_event(subscription_id, pause_day, "pause")
                add_event(subscription_id, resume_day, "resume")
        elif status == "P":
            pause_day = started_on + timedelta(days=int(rng.integers(30, 61)))
            add_event(subscription_id, pause_day, "pause")
        else:
            max_days = (preset.end_date - started_on).days
            ended_on = started_on + timedelta(days=int(rng.integers(30, max_days + 1)))
            add_event(subscription_id, ended_on, "cancel")

        subscriptions.append(
            (
                subscription_id,
                customer_id,
                plan_id,
                started_on,
                ended_on,
                status,
                monthly_price_cents,
            )
        )

    return plans, subscriptions, events


def generate_seed_data(preset: SeedPreset) -> SeedData:
    """Generate the complete deterministic snapshot for ``preset``."""
    rng = np.random.Generator(np.random.PCG64(preset.seed))
    fake = Faker("en_US")
    fake.seed_instance(preset.seed)
    tz = ZoneInfo(preset.timezone)

    categories = _generate_categories(preset)
    products, product_prices = _generate_products(preset, categories, rng)
    customers = _generate_customers(preset, fake, rng)
    orders, order_items, refunds, shipments = _generate_orders(preset, product_prices, tz, rng)
    plans, subscriptions, events = _generate_subscriptions(preset, tz, rng)

    return SeedData(
        categories=categories,
        products=products,
        customers=customers,
        orders=orders,
        order_items=order_items,
        refunds=refunds,
        plans=plans,
        subscriptions=subscriptions,
        subscription_events=events,
        shipments=shipments,
    )


def dataset_digest(data: SeedData) -> str:
    """Return a SHA-256 digest over every generated row and column."""
    digest = sha256()
    table_lists: tuple[tuple[str, list[Row]], ...] = (
        ("categories", data.categories),
        ("products", data.products),
        ("customers", data.customers),
        ("orders", data.orders),
        ("order_items", data.order_items),
        ("refunds", data.refunds),
        ("plans", data.plans),
        ("subscriptions", data.subscriptions),
        ("subscription_events", data.subscription_events),
        ("shipments", data.shipments),
    )
    for table_name, rows in table_lists:
        digest.update(table_name.encode())
        digest.update(b"\n")
        for row in rows:
            digest.update(repr(row).encode())
            digest.update(b"\n")
    return digest.hexdigest()
