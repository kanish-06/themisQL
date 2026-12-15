import pytest
from themis_llm.prompts import SYSTEM_PROMPT, build_c0_prompts, build_user_prompt

DDL = "CREATE VIEW analytics.products (\n    product_id integer NOT NULL\n);"


def test_build_c0_prompts_is_deterministic_and_temperature_zero() -> None:
    first = build_c0_prompts("How many products are there?", DDL)
    second = build_c0_prompts("How many products are there?", DDL)

    assert first == second
    assert first.temperature == 0.0
    assert first.system_prompt == SYSTEM_PROMPT


def test_system_prompt_requests_the_fixed_sql_schema() -> None:
    for key in ("`sql`", "`tables_used`", "`assumptions`"):
        assert key in SYSTEM_PROMPT
    assert "analytics" in SYSTEM_PROMPT
    assert "SELECT" in SYSTEM_PROMPT
    assert "exactly one" in SYSTEM_PROMPT


def test_user_prompt_contains_question_and_full_ddl() -> None:
    prompt = build_user_prompt("How many products are there?", DDL)

    assert "How many products are there?" in prompt
    assert "CREATE VIEW analytics.products" in prompt
    assert '"sql"' in prompt


def test_whitespace_is_normalized_at_the_edges() -> None:
    prompt = build_user_prompt("  question  ", f"\n{DDL}\n")

    assert prompt.startswith("Question:\nquestion\n")
    assert "\n\nFull DDL for the analytics schema:\nCREATE VIEW" in prompt


@pytest.mark.parametrize("question", ["", "   "])
def test_empty_question_is_rejected(question: str) -> None:
    with pytest.raises(ValueError, match="question"):
        build_user_prompt(question, DDL)


def test_empty_ddl_is_rejected() -> None:
    with pytest.raises(ValueError, match="ddl"):
        build_user_prompt("question", "  ")
