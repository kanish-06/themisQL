"""Unit tests for deterministic generation and the deliberate seed traps."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterator
from datetime import UTC, date, datetime

import pytest
from themis_seed.generator import SeedData, dataset_digest, generate_seed_data
from themis_seed.presets import SMALL

# Computed with the Faker/NumPy versions pinned in uv.lock. If either library's
# generation behavior changes, this test fails until the lock and golden data
# are reviewed together with data_card.md.
EXPECTED_SMALL_DIGEST = "21ac9d33f4e10b55e3ba6c12adcd9d51472d1eb0e3c96088ffa5862f9ae0eeb2"


@pytest.fixture(scope="module")
def small_data() -> Iterator[SeedData]:
    yield generate_seed_data(SMALL)


def _int(value: object) -> int:
    assert isinstance(value, int)
    return value


def _datetime(value: object) -> datetime:
    assert isinstance(value, datetime)
    return value


def _date(value: object) -> date:
    assert isinstance(value, date)
    return value


def test_small_preset_counts_and_digest_are_pinned(small_data: SeedData) -> None:
    assert SMALL.order_count == 50_000
    assert len(small_data.categories) == 12
    assert len(small_data.products) == 160
    assert len(small_data.customers) == 18_000
    assert len(small_data.orders) == 50_000
    assert len(small_data.plans) == 4
    assert len(small_data.subscriptions) == 6_000
    assert len(small_data.refunds) == 5_776
    assert dataset_digest(small_data) == EXPECTED_SMALL_DIGEST


def test_generation_is_repeatable(small_data: SeedData) -> None:
    # A second full generation catches accidental use of unseeded process state.
    second = generate_seed_data(SMALL)
    assert dataset_digest(second) == dataset_digest(small_data)


def test_refunds_are_partial_capped_and_sometimes_multiple(small_data: SeedData) -> None:
    net_by_item: dict[int, int] = {}
    gross_by_order: dict[int, int] = defaultdict(int)
    for row in small_data.order_items:
        net_by_item[_int(row[0])] = _int(row[5]) - _int(row[6])
        gross_by_order[_int(row[1])] += _int(row[5])

    refund_total: dict[int, int] = defaultdict(int)
    refund_count: dict[int, int] = defaultdict(int)
    for row in small_data.refunds:
        item_id = _int(row[1])
        amount = _int(row[3])
        assert amount > 0
        refund_total[item_id] += amount
        refund_count[item_id] += 1

    assert refund_total
    assert all(refund_total[item_id] <= net for item_id, net in net_by_item.items())
    assert any(count > 1 for count in refund_count.values()), (
        "expected at least one order item with multiple partial refunds"
    )
    assert any(refund_total[item_id] < net for item_id, net in net_by_item.items()), (
        "expected partial refunds to exist"
    )

    # Legacy revenue is intentionally wrong: it is gross of discounts/refunds and
    # includes cancelled/pending orders.
    cancelled_with_legacy_revenue = 0
    for row in small_data.orders:
        order_id = _int(row[0])
        status = row[4]
        assert status in {"P", "S", "C", "X"}
        legacy = _int(row[5])
        assert legacy == gross_by_order[order_id]
        if status == "X" and legacy > 0:
            cancelled_with_legacy_revenue += 1
    assert cancelled_with_legacy_revenue > 0


def test_test_accounts_soft_deletes_and_utc_local_dates(small_data: SeedData) -> None:
    test_customers = [row for row in small_data.customers if row[6] is True]
    visible_test_customers = [row for row in test_customers if row[8] is None]
    soft_deleted = [row for row in small_data.customers if row[8] is not None]
    assert len(test_customers) == 364
    assert len(visible_test_customers) == 352
    assert len(soft_deleted) == 562

    deleted_customer_ids = {_int(row[0]) for row in soft_deleted}
    mismatch_count = 0
    visible_mismatch_count = 0
    for row in small_data.orders:
        order_ts_utc = _datetime(row[2])
        order_date_local = _date(row[3])
        assert order_ts_utc.tzinfo is not None
        if order_ts_utc.astimezone(UTC).date() != order_date_local:
            mismatch_count += 1
            if _int(row[1]) not in deleted_customer_ids:
                visible_mismatch_count += 1
    assert mismatch_count == 20_556
    assert visible_mismatch_count == 18_866


def test_subscription_status_matches_latest_event(small_data: SeedData) -> None:
    latest_event: dict[int, tuple[datetime, str]] = {}
    for row in small_data.subscription_events:
        subscription_id = _int(row[1])
        event_ts = _datetime(row[2])
        event_type = str(row[3])
        previous = latest_event.get(subscription_id)
        if previous is None or event_ts > previous[0]:
            latest_event[subscription_id] = (event_ts, event_type)

    status_from_event = {"start": "A", "resume": "A", "pause": "P", "cancel": "C"}
    assert len(small_data.subscriptions) == 6_000
    for row in small_data.subscriptions:
        subscription_id = _int(row[0])
        ended_on = row[4]
        status = row[5]
        assert status in {"A", "P", "C"}
        if status == "C":
            assert ended_on is not None
        else:
            assert ended_on is None
        _, last_event = latest_event[subscription_id]
        assert status_from_event[last_event] == status
