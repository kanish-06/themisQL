"""Failure taxonomy and guardrail/executor/LLM error classification."""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum

from themis_core.executor import ExecutionError
from themis_core.guardrails import GuardrailRejection, GuardrailRejectionCode
from themis_core.sanitization import sanitize_error


class FailureClass(StrEnum):
    """Stable failure classes from the architecture plan."""

    PARSE_ERROR = "parse_error"
    UNKNOWN_IDENTIFIER = "unknown_identifier"
    POLICY_HARD = "policy_hard"
    POLICY_SCOPE = "policy_scope"
    COST_RED = "cost_red"
    DB_ERROR = "db_error"
    TIMEOUT = "timeout"
    EMPTY_RESULT = "empty_result"
    INFRA = "infra"


@dataclass(frozen=True, slots=True)
class FailurePolicy:
    """How the bounded repair loop treats one failure class."""

    repairable: bool
    max_repairs: int | None = None
    security_event: bool = False


# ``max_repairs=None`` means the failure is limited only by the shared
# three-generation budget. ``INFRA`` is retried by the orchestrator without
# charging the repair budget, so it is not a generation repair.
FAILURE_POLICIES: dict[FailureClass, FailurePolicy] = {
    FailureClass.PARSE_ERROR: FailurePolicy(repairable=True),
    FailureClass.UNKNOWN_IDENTIFIER: FailurePolicy(repairable=True),
    FailureClass.POLICY_HARD: FailurePolicy(
        repairable=False,
        max_repairs=0,
        security_event=True,
    ),
    FailureClass.POLICY_SCOPE: FailurePolicy(repairable=True, max_repairs=1),
    FailureClass.COST_RED: FailurePolicy(repairable=True),
    FailureClass.DB_ERROR: FailurePolicy(repairable=True),
    FailureClass.TIMEOUT: FailurePolicy(repairable=True, max_repairs=1),
    FailureClass.EMPTY_RESULT: FailurePolicy(repairable=False, max_repairs=0),
    FailureClass.INFRA: FailurePolicy(repairable=False, max_repairs=0),
}


@dataclass(frozen=True, slots=True)
class Failure:
    """Classified failure with model-feedback-safe text."""

    failure_class: FailureClass
    message: str
    sanitized_error: str
    error_code: str | None = None
    repairable: bool = False
    max_repairs: int | None = 0
    security_event: bool = False
    transient: bool = False

    @property
    def class_name(self) -> str:
        return self.failure_class.value


_GUARDRAIL_CLASSIFICATION: dict[GuardrailRejectionCode, FailureClass] = {
    GuardrailRejectionCode.PARSE_ERROR: FailureClass.PARSE_ERROR,
    GuardrailRejectionCode.CROSS_CHECK_MISMATCH: FailureClass.POLICY_HARD,
    GuardrailRejectionCode.MULTIPLE_STATEMENTS: FailureClass.POLICY_HARD,
    GuardrailRejectionCode.FORBIDDEN_STATEMENT: FailureClass.POLICY_HARD,
    GuardrailRejectionCode.FORBIDDEN_NODE: FailureClass.POLICY_HARD,
    GuardrailRejectionCode.FORBIDDEN_FUNCTION: FailureClass.POLICY_HARD,
    GuardrailRejectionCode.FORBIDDEN_RELATION: FailureClass.POLICY_SCOPE,
    GuardrailRejectionCode.PII_COLUMN: FailureClass.POLICY_SCOPE,
    GuardrailRejectionCode.UNKNOWN_IDENTIFIER: FailureClass.UNKNOWN_IDENTIFIER,
    GuardrailRejectionCode.INVALID_LIMIT: FailureClass.PARSE_ERROR,
    GuardrailRejectionCode.SERIALIZATION_ERROR: FailureClass.PARSE_ERROR,
}


def classify_guardrail_rejection(exc: GuardrailRejection) -> Failure:
    """Map a guardrail rejection to the plan's failure taxonomy."""

    failure_class = _GUARDRAIL_CLASSIFICATION.get(exc.code, FailureClass.POLICY_HARD)
    policy = FAILURE_POLICIES[failure_class]
    message = sanitize_error(exc.message)
    return Failure(
        failure_class=failure_class,
        message=message,
        sanitized_error=message,
        error_code=exc.code.value,
        repairable=policy.repairable,
        max_repairs=policy.max_repairs,
        security_event=policy.security_event,
    )


def classify_execution_error(exc: ExecutionError) -> Failure:
    """Map execution failures to timeout, infrastructure or repairable DB errors."""

    if exc.timed_out:
        failure_class = FailureClass.TIMEOUT
    elif exc.transient:
        failure_class = FailureClass.INFRA
    else:
        failure_class = FailureClass.DB_ERROR
    policy = FAILURE_POLICIES[failure_class]
    message = sanitize_error(str(exc))
    return Failure(
        failure_class=failure_class,
        message=message,
        sanitized_error=message,
        error_code=exc.sqlstate,
        repairable=policy.repairable,
        max_repairs=policy.max_repairs,
        security_event=policy.security_event,
        transient=exc.transient,
    )


def failure_for_class(
    failure_class: FailureClass,
    message: str,
    *,
    error_code: str | None = None,
    transient: bool = False,
) -> Failure:
    """Build a classified failure for orchestrator-owned failure sources."""

    policy = FAILURE_POLICIES[failure_class]
    sanitized = sanitize_error(message)
    return Failure(
        failure_class=failure_class,
        message=sanitized,
        sanitized_error=sanitized,
        error_code=error_code,
        repairable=policy.repairable,
        max_repairs=policy.max_repairs,
        security_event=policy.security_event,
        transient=transient,
    )
