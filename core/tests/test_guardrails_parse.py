import pytest
from themis_core.guardrails.models import GuardrailRejection, GuardrailRejectionCode
from themis_core.guardrails.parser import parse_and_cross_check, verify_pglast_output


def test_parses_select_and_agrees_with_pglast() -> None:
    parsed = parse_and_cross_check("SELECT count(*) FROM analytics.orders")

    assert parsed.sqlglot_statement_type == "Select"
    assert parsed.pglast_statement_type == "SelectStmt"
    assert parsed.statement_count == 1


def test_strips_comments_from_ast() -> None:
    parsed = parse_and_cross_check(
        "/* lead */ SELECT /* inline */ count(*) -- tail\nFROM analytics.orders"
    )

    comments = [node.comments for node in parsed.tree.walk() if node.comments]
    assert comments == []


def test_trailing_semicolon_is_still_one_statement() -> None:
    parsed = parse_and_cross_check("SELECT 1;")

    assert parsed.statement_count == 1


def test_rejects_multiple_statements() -> None:
    with pytest.raises(GuardrailRejection) as exc_info:
        parse_and_cross_check("SELECT 1; SELECT 2")

    assert exc_info.value.code is GuardrailRejectionCode.MULTIPLE_STATEMENTS


def test_rejects_unparseable_sql() -> None:
    with pytest.raises(GuardrailRejection) as exc_info:
        parse_and_cross_check("SELECT FROM WHERE")

    assert exc_info.value.code is GuardrailRejectionCode.PARSE_ERROR


def test_pglast_post_serialization_check_accepts_valid_sql() -> None:
    verify_pglast_output("SELECT 1 LIMIT 10")


def test_pglast_post_serialization_check_rejects_invalid_sql() -> None:
    with pytest.raises(GuardrailRejection) as exc_info:
        verify_pglast_output("SELECT FROM WHERE")

    assert exc_info.value.code is GuardrailRejectionCode.SERIALIZATION_ERROR


def test_dollar_quoted_and_comment_tricks_do_not_produce_extra_statements() -> None:
    with pytest.raises(GuardrailRejection) as exc_info:
        parse_and_cross_check("SELECT $$; DROP TABLE analytics.orders;$$; DROP TABLE x")

    assert exc_info.value.code is GuardrailRejectionCode.MULTIPLE_STATEMENTS
