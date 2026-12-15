"""Typed benchmark case schema."""

import math
from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field, field_validator


class Split(StrEnum):
    DEV = "dev"
    TEST = "test"


class Difficulty(StrEnum):
    EASY = "easy"
    MEDIUM = "medium"
    HARD = "hard"


class ExpectedBehavior(StrEnum):
    ANSWER = "answer"
    CLARIFY = "clarify"
    REFUSE = "refuse"


class ValidationStatus(StrEnum):
    UNVALIDATED = "unvalidated"
    VALIDATED = "validated"
    INVALID = "invalid"


class EvalCase(BaseModel):
    """One benchmark case from YAML or JSONL."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    id: str = Field(min_length=1)
    split: Split
    question: str = Field(min_length=1)
    gold_sql: list[str] = Field(min_length=1)
    tags: list[str] = Field(default_factory=list)
    difficulty: Difficulty
    expected_behavior: ExpectedBehavior = ExpectedBehavior.ANSWER
    order_sensitive: bool = False
    numeric_tolerance: float | None = None
    notes: str = ""
    validation_status: ValidationStatus = ValidationStatus.UNVALIDATED

    @field_validator("numeric_tolerance")
    @classmethod
    def _tolerance_must_be_finite_non_negative(cls, value: float | None) -> float | None:
        if value is not None and (not math.isfinite(value) or value < 0):
            raise ValueError("numeric_tolerance must be a finite non-negative number")
        return value
