import pytest
from themis_llm import (
    REPAIR_SYSTEM_PROMPT,
    build_repair_prompts,
    build_repair_user_prompt,
)

_DDL = "CREATE VIEW analytics.products (product_id integer NOT NULL);"
_ERROR = 'column "nmae" does not exist'


def test_repair_prompt_is_deterministic_and_contains_required_context() -> None:
    first = build_repair_prompts(
        "How many products are there?",
        "SELECT nmae FROM analytics.products",
        "unknown_identifier",
        _ERROR,
        _DDL,
        attempt_number=2,
    )
    second = build_repair_prompts(
        "How many products are there?",
        "SELECT nmae FROM analytics.products",
        "unknown_identifier",
        _ERROR,
        _DDL,
        attempt_number=2,
    )

    assert first == second
    assert first.temperature == 0.0
    assert REPAIR_SYSTEM_PROMPT in first.system_prompt
    assert "Repair mode" in first.system_prompt
    assert "How many products are there?" in first.user_prompt
    assert "Previous SQL that failed" in first.user_prompt
    assert "SELECT nmae FROM analytics.products" in first.user_prompt
    assert "unknown_identifier" in first.user_prompt
    assert "Attempt: 2 of 3" in first.user_prompt
    assert _ERROR in first.user_prompt
    assert _DDL in first.user_prompt
    assert "Do not use Markdown" not in first.user_prompt


def test_repair_prompt_does_not_add_dynamic_timestamps() -> None:
    prompt = build_repair_user_prompt(
        "q",
        "SELECT 1",
        "db_error",
        "division by zero",
        _DDL,
        attempt_number=2,
    )

    assert "2026" not in prompt
    assert "timestamp" not in prompt.lower()


@pytest.mark.parametrize(
    ("kwargs", "message"),
    [
        ({"question": " "}, "question"),
        ({"previous_sql": " "}, "previous_sql"),
        ({"failure_class": " "}, "failure_class"),
        ({"sanitized_error": " "}, "sanitized_error"),
        ({"ddl": " "}, "ddl"),
        ({"attempt_number": 0}, "attempt numbers"),
        ({"attempt_number": 4}, "attempt_number"),
    ],
)
def test_repair_prompt_validates_inputs(kwargs: dict[str, object], message: str) -> None:
    values: dict[str, object] = {
        "question": "q",
        "previous_sql": "SELECT 1",
        "failure_class": "db_error",
        "sanitized_error": "division by zero",
        "ddl": _DDL,
        "attempt_number": 2,
    }
    values.update(kwargs)

    with pytest.raises(ValueError, match=message):
        build_repair_user_prompt(**values)  # type: ignore[arg-type]
