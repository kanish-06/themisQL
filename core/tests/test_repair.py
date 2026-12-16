from dataclasses import dataclass

import pytest
from themis_core.orchestration.failures import Failure, FailureClass, failure_for_class
from themis_core.orchestration.repair import (
    DEFAULT_MAX_GENERATION_ATTEMPTS,
    RepairLedger,
    RepairReason,
    normalized_sql_fingerprint,
)


@dataclass
class _Clock:
    now: float = 0.0

    def __call__(self) -> float:
        return self.now


def _failure(failure_class: FailureClass, *, message: str = "failed") -> Failure:
    return failure_for_class(failure_class, message)


def test_shared_budget_is_three_total_generations() -> None:
    ledger = RepairLedger()
    ledger.record_attempt(1, "SELECT 1")
    ledger.record_attempt(2, "SELECT 2")
    ledger.record_attempt(3, "SELECT 3")

    decision = ledger.reserve_repair(
        _failure(FailureClass.PARSE_ERROR),
        attempt_number=3,
    )

    assert DEFAULT_MAX_GENERATION_ATTEMPTS == 3
    assert decision.allowed is False
    assert decision.reason is RepairReason.BUDGET_EXHAUSTED
    assert decision.remaining_attempts == 0


def test_shared_budget_allows_a_second_attempt_after_initial_failure() -> None:
    ledger = RepairLedger()
    ledger.record_attempt(1, "SELECT missing")

    decision = ledger.reserve_repair(
        _failure(FailureClass.UNKNOWN_IDENTIFIER),
        attempt_number=1,
    )

    assert decision.allowed is True
    assert decision.remaining_attempts == 2


def test_policy_scope_is_repairable_only_once() -> None:
    ledger = RepairLedger()
    failure = _failure(FailureClass.POLICY_SCOPE)

    ledger.record_attempt(1, "SELECT * FROM warehouse.orders")
    first = ledger.reserve_repair(failure, attempt_number=1)
    ledger.record_attempt(2, "SELECT * FROM warehouse.customers")
    second = ledger.reserve_repair(failure, attempt_number=2)

    assert first.allowed is True
    assert second.allowed is False
    assert second.reason is RepairReason.CLASS_LIMIT


def test_timeout_is_repairable_only_once() -> None:
    ledger = RepairLedger()
    failure = _failure(FailureClass.TIMEOUT)

    ledger.record_attempt(1, "SELECT 1")
    assert ledger.reserve_repair(failure, attempt_number=1).allowed is True
    ledger.record_attempt(2, "SELECT 2")
    assert ledger.reserve_repair(failure, attempt_number=2).reason is RepairReason.CLASS_LIMIT


def test_policy_hard_and_empty_result_are_never_repairable() -> None:
    ledger = RepairLedger()
    ledger.record_attempt(1, "SELECT 1")

    hard = ledger.reserve_repair(
        _failure(FailureClass.POLICY_HARD),
        attempt_number=1,
    )
    empty = ledger.reserve_repair(
        _failure(FailureClass.EMPTY_RESULT),
        attempt_number=1,
    )

    assert hard.reason is RepairReason.NOT_REPAIRABLE
    assert empty.reason is RepairReason.NOT_REPAIRABLE


def test_infra_is_retried_without_charging_the_repair_budget() -> None:
    ledger = RepairLedger()
    ledger.record_attempt(1, "SELECT 1")

    decision = ledger.reserve_repair(
        _failure(FailureClass.INFRA),
        attempt_number=1,
    )

    assert decision.reason is RepairReason.INFRA_RETRY
    assert ledger.remaining_attempts == 2


def test_duplicate_normalized_ast_is_detected() -> None:
    ledger = RepairLedger()
    ledger.record_attempt(1, "SELECT  a + b  FROM analytics.orders")

    assert ledger.is_duplicate("select a+b from analytics.orders -- reformatted") is True
    assert ledger.is_duplicate("SELECT a + b FROM analytics.customers") is False
    assert normalized_sql_fingerprint("SELECT 1") == normalized_sql_fingerprint(" select 1 ")


def test_duplicate_attempt_cannot_be_recorded_twice() -> None:
    ledger = RepairLedger()
    ledger.record_attempt(1, "SELECT 1")

    with pytest.raises(ValueError, match="duplicate"):
        ledger.record_attempt(2, "SELECT 1")


def test_wall_clock_cap_blocks_repairs() -> None:
    clock = _Clock()
    ledger = RepairLedger(wall_clock_seconds=10.0, clock=clock)
    ledger.record_attempt(1, "SELECT 1")
    clock.now = 11.0

    decision = ledger.reserve_repair(
        _failure(FailureClass.PARSE_ERROR),
        attempt_number=1,
    )

    assert decision.allowed is False
    assert decision.reason is RepairReason.WALL_CLOCK_EXCEEDED


def test_invalid_ledger_configuration_is_rejected() -> None:
    with pytest.raises(ValueError, match="max_attempts"):
        RepairLedger(max_attempts=0)
    with pytest.raises(ValueError, match="wall_clock_seconds"):
        RepairLedger(wall_clock_seconds=0)
