import pytest
from themis_core.executor import ExecutionError
from themis_core.guardrails import GuardrailRejection, GuardrailRejectionCode
from themis_core.orchestration.failures import (
    FailureClass,
    classify_execution_error,
    classify_guardrail_rejection,
    failure_for_class,
)
from themis_core.sanitization import sanitize_error


@pytest.mark.parametrize(
    ("code", "expected"),
    [
        (GuardrailRejectionCode.PARSE_ERROR, FailureClass.PARSE_ERROR),
        (GuardrailRejectionCode.SERIALIZATION_ERROR, FailureClass.PARSE_ERROR),
        (GuardrailRejectionCode.INVALID_LIMIT, FailureClass.PARSE_ERROR),
        (GuardrailRejectionCode.UNKNOWN_IDENTIFIER, FailureClass.UNKNOWN_IDENTIFIER),
        (GuardrailRejectionCode.FORBIDDEN_RELATION, FailureClass.POLICY_SCOPE),
        (GuardrailRejectionCode.PII_COLUMN, FailureClass.POLICY_SCOPE),
        (GuardrailRejectionCode.FORBIDDEN_STATEMENT, FailureClass.POLICY_HARD),
        (GuardrailRejectionCode.FORBIDDEN_FUNCTION, FailureClass.POLICY_HARD),
        (GuardrailRejectionCode.MULTIPLE_STATEMENTS, FailureClass.POLICY_HARD),
        (GuardrailRejectionCode.CROSS_CHECK_MISMATCH, FailureClass.POLICY_HARD),
    ],
)
def test_guardrail_classification(code: GuardrailRejectionCode, expected: FailureClass) -> None:
    failure = classify_guardrail_rejection(GuardrailRejection(code, "rejected"))

    assert failure.failure_class is expected
    assert failure.error_code == code.value


def test_policy_hard_is_never_repairable_and_is_a_security_event() -> None:
    failure = classify_guardrail_rejection(
        GuardrailRejection(
            GuardrailRejectionCode.FORBIDDEN_FUNCTION,
            "forbidden function: pg_sleep",
        )
    )

    assert failure.repairable is False
    assert failure.max_repairs == 0
    assert failure.security_event is True


def test_policy_scope_and_timeout_are_repairable_once() -> None:
    scope = classify_guardrail_rejection(
        GuardrailRejection(GuardrailRejectionCode.FORBIDDEN_RELATION, "warehouse.orders")
    )
    timeout = classify_execution_error(
        ExecutionError("canceling statement due to statement timeout", timed_out=True)
    )

    assert scope.failure_class is FailureClass.POLICY_SCOPE
    assert scope.repairable is True and scope.max_repairs == 1
    assert timeout.failure_class is FailureClass.TIMEOUT
    assert timeout.repairable is True and timeout.max_repairs == 1


def test_db_error_and_infra_classification() -> None:
    db_error = classify_execution_error(ExecutionError("invalid input syntax for type integer"))
    infra = classify_execution_error(ExecutionError("could not connect to server", transient=True))

    assert db_error.failure_class is FailureClass.DB_ERROR
    assert db_error.repairable is True
    assert infra.failure_class is FailureClass.INFRA
    assert infra.transient is True
    assert infra.repairable is False


def test_empty_result_is_not_an_error_and_not_repairable() -> None:
    failure = failure_for_class(FailureClass.EMPTY_RESULT, "query returned zero rows")

    assert failure.repairable is False
    assert failure.max_repairs == 0


def test_sanitize_error_strips_dsn_hosts_paths_and_row_values() -> None:
    message = (
        "could not connect postgresql://themis:secret@db.internal:5432/themis_target "
        "host=db.internal path /var/lib/postgresql/data/db.log "
        "Key (email)=(alice@example.com) already exists "
        "DETAIL: Key (email)=(alice@example.com) already exists. "
        'invalid input syntax for type integer: "42"'
    )

    sanitized = sanitize_error(message)

    assert "secret" not in sanitized
    assert "db.internal" not in sanitized
    assert "/var/lib/postgresql" not in sanitized
    assert "alice@example.com" not in sanitized
    assert '"42"' not in sanitized
    assert "<redacted>" in sanitized
    assert "<path>" in sanitized


def test_sanitize_error_preserves_identifier_diagnostics() -> None:
    sanitized = sanitize_error('column "missing_col" does not exist')

    assert sanitized == 'column "missing_col" does not exist'


def test_sanitize_error_bounds_length() -> None:
    assert len(sanitize_error("x" * 2_000, max_length=120)) == 120
