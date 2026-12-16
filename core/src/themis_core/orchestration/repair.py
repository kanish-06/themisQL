"""Bounded repair ledger: shared attempt budget, wall clock and AST hashes."""

from __future__ import annotations

import hashlib
import time
from collections.abc import Callable
from dataclasses import dataclass
from enum import StrEnum

import sqlglot
from sqlglot import exp

from themis_core.orchestration.failures import Failure, FailureClass

DEFAULT_MAX_GENERATION_ATTEMPTS = 3
DEFAULT_REPAIR_WALL_CLOCK_SECONDS = 60.0


class RepairReason(StrEnum):
    """Machine-readable reason for a repair decision."""

    ALLOWED = "allowed"
    NOT_REPAIRABLE = "not_repairable"
    CLASS_LIMIT = "class_limit"
    BUDGET_EXHAUSTED = "budget_exhausted"
    WALL_CLOCK_EXCEEDED = "wall_clock_exceeded"
    INFRA_RETRY = "infra_retry"


@dataclass(frozen=True, slots=True)
class RepairDecision:
    """Whether another generation may be attempted and why."""

    allowed: bool
    reason: RepairReason
    failure_class: FailureClass | None = None
    attempt_number: int | None = None
    remaining_attempts: int = 0


class RepairLedger:
    """Tracks every generated SQL attempt for one request."""

    def __init__(
        self,
        *,
        max_attempts: int = DEFAULT_MAX_GENERATION_ATTEMPTS,
        wall_clock_seconds: float = DEFAULT_REPAIR_WALL_CLOCK_SECONDS,
        clock: Callable[[], float] | None = None,
    ) -> None:
        if max_attempts < 1:
            raise ValueError("max_attempts must be at least 1")
        if wall_clock_seconds <= 0:
            raise ValueError("wall_clock_seconds must be positive")
        self._max_attempts = max_attempts
        self._wall_clock_seconds = wall_clock_seconds
        self._clock = clock or time.monotonic
        self._started_at = self._clock()
        self._attempts: list[tuple[int, str]] = []
        self._seen_fingerprints: set[str] = set()
        self._class_counts: dict[FailureClass, int] = {}

    @property
    def max_attempts(self) -> int:
        return self._max_attempts

    @property
    def attempts_recorded(self) -> int:
        return len(self._attempts)

    @property
    def remaining_attempts(self) -> int:
        return max(0, self._max_attempts - self.attempts_recorded)

    @property
    def elapsed_seconds(self) -> float:
        return max(0.0, self._clock() - self._started_at)

    def is_duplicate(self, sql: str) -> bool:
        """Return true when ``sql`` matches an earlier attempt's fingerprint."""

        return normalized_sql_fingerprint(sql) in self._seen_fingerprints

    def record_attempt(self, attempt_number: int, sql: str) -> str:
        """Record one generated SQL string and return its stable fingerprint."""

        if attempt_number < 1:
            raise ValueError("attempt_number must be at least 1")
        if self.attempts_recorded >= self._max_attempts:
            raise ValueError("generation attempt budget exceeded")
        fingerprint = normalized_sql_fingerprint(sql)
        if fingerprint in self._seen_fingerprints:
            raise ValueError("duplicate SQL fingerprint cannot be recorded")
        self._attempts.append((attempt_number, fingerprint))
        self._seen_fingerprints.add(fingerprint)
        return fingerprint

    def reserve_repair(self, failure: Failure, *, attempt_number: int) -> RepairDecision:
        """Decide whether a failed attempt can be followed by another generation."""

        if failure.failure_class is FailureClass.INFRA:
            return RepairDecision(
                allowed=False,
                reason=RepairReason.INFRA_RETRY,
                failure_class=failure.failure_class,
                attempt_number=attempt_number,
                remaining_attempts=self.remaining_attempts,
            )
        if not failure.repairable:
            return RepairDecision(
                allowed=False,
                reason=RepairReason.NOT_REPAIRABLE,
                failure_class=failure.failure_class,
                attempt_number=attempt_number,
                remaining_attempts=self.remaining_attempts,
            )
        if self.elapsed_seconds >= self._wall_clock_seconds:
            return RepairDecision(
                allowed=False,
                reason=RepairReason.WALL_CLOCK_EXCEEDED,
                failure_class=failure.failure_class,
                attempt_number=attempt_number,
                remaining_attempts=self.remaining_attempts,
            )
        used = self._class_counts.get(failure.failure_class, 0)
        if failure.max_repairs is not None and used >= failure.max_repairs:
            return RepairDecision(
                allowed=False,
                reason=RepairReason.CLASS_LIMIT,
                failure_class=failure.failure_class,
                attempt_number=attempt_number,
                remaining_attempts=self.remaining_attempts,
            )
        if self.remaining_attempts <= 0:
            return RepairDecision(
                allowed=False,
                reason=RepairReason.BUDGET_EXHAUSTED,
                failure_class=failure.failure_class,
                attempt_number=attempt_number,
                remaining_attempts=0,
            )

        self._class_counts[failure.failure_class] = used + 1
        return RepairDecision(
            allowed=True,
            reason=RepairReason.ALLOWED,
            failure_class=failure.failure_class,
            attempt_number=attempt_number,
            remaining_attempts=self.remaining_attempts,
        )


def normalized_sql_fingerprint(sql: str) -> str:
    """Hash the normalized sqlglot AST, falling back to normalized text.

    Comments and formatting are ignored when the SQL parses. Unparseable SQL is
    still deduplicated by a whitespace-normalized text hash so repeated garbage
    cannot consume the entire repair budget indefinitely.
    """

    text = " ".join(sql.split())
    try:
        tree = sqlglot.parse_one(sql, read="postgres")
    except Exception:
        return hashlib.sha256(f"text:{text}".encode()).hexdigest()

    if tree is None:
        return hashlib.sha256(f"text:{text}".encode()).hexdigest()
    for node in tree.walk():
        if isinstance(node, exp.Expression) and node.comments:
            node.comments = None
    canonical = tree.sql(dialect="postgres", pretty=False)
    return hashlib.sha256(f"ast:{canonical}".encode()).hexdigest()
