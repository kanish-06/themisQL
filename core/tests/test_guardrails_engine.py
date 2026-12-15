import pytest
from themis_core.guardrails import (
    CheckStatus,
    GuardrailRejection,
    GuardrailRejectionCode,
    GuardrailReport,
    ValidatedSQL,
    validate_sql,
)
from themis_core.guardrails import engine as engine_module
from themis_core.schema import SchemaColumn, SchemaSnapshot, SchemaView


def _snapshot() -> SchemaSnapshot:
    return SchemaSnapshot(
        views=(
            SchemaView(
                name="orders",
                comment="Curated orders",
                columns=(
                    SchemaColumn("order_id", "bigint", True, None),
                    SchemaColumn("customer_id", "bigint", True, None),
                    SchemaColumn("amt_c", "integer", True, None),
                ),
            ),
            SchemaView(
                name="products",
                comment=None,
                columns=(SchemaColumn("product_id", "integer", True, None),),
            ),
        )
    )


def test_injects_limit_and_serializes_from_ast() -> None:
    validated = validate_sql(
        "/* attack */ SELECT order_id FROM analytics.orders -- tail",
        _snapshot(),
        max_rows=50,
    )

    assert isinstance(validated, ValidatedSQL)
    assert validated.sql == "SELECT order_id FROM analytics.orders LIMIT 50"
    assert "/*" not in validated.sql
    assert "--" not in validated.sql
    report = validated.report
    assert report.original_limit is None
    assert report.effective_limit == 50
    assert [(r.kind) for r in report.rewrites] == ["inject_limit"]
    assert "parse_and_cross_check" in report.checks_run
    assert "post_serialization_pglast" in report.checks_run
    assert all(check.status is not CheckStatus.FAIL for check in report.checks)


def test_retains_existing_limit_below_cap_and_clamps_above_cap() -> None:
    kept = validate_sql("SELECT order_id FROM analytics.orders LIMIT 5", _snapshot(), max_rows=50)
    clamped = validate_sql(
        "SELECT order_id FROM analytics.orders LIMIT 500", _snapshot(), max_rows=50
    )

    assert kept.sql == "SELECT order_id FROM analytics.orders LIMIT 5"
    assert kept.report.rewrites == ()
    assert kept.report.original_limit == 5
    assert kept.report.effective_limit == 5
    assert clamped.sql == "SELECT order_id FROM analytics.orders LIMIT 50"
    assert [r.kind for r in clamped.report.rewrites] == ["clamp_limit"]
    assert clamped.report.original_limit == 500
    assert clamped.report.effective_limit == 50


def test_wraps_set_operation_in_subselect_with_outer_limit() -> None:
    validated = validate_sql(
        "SELECT order_id FROM analytics.orders UNION ALL "
        "SELECT order_id FROM analytics.orders LIMIT 500",
        _snapshot(),
        max_rows=50,
    )

    assert validated.sql.startswith("SELECT * FROM (SELECT order_id FROM analytics.orders")
    assert validated.sql.endswith("AS _themis_limit LIMIT 50")
    assert "LIMIT 500" not in validated.sql
    assert validated.report.original_limit == 500
    assert validated.report.effective_limit == 50
    assert [r.kind for r in validated.report.rewrites] == ["clamp_limit"]


def test_limit_all_is_clamped() -> None:
    validated = validate_sql(
        "SELECT order_id FROM analytics.orders LIMIT ALL", _snapshot(), max_rows=25
    )

    assert validated.sql == "SELECT order_id FROM analytics.orders LIMIT 25"
    assert validated.report.effective_limit == 25


def test_rejects_non_literal_limit() -> None:
    with pytest.raises(GuardrailRejection) as exc_info:
        validate_sql(
            "SELECT order_id FROM analytics.orders LIMIT (SELECT 1)",
            _snapshot(),
        )
    assert exc_info.value.code is GuardrailRejectionCode.INVALID_LIMIT
    assert exc_info.value.report is not None


def test_schema_qualification_rejects_unknown_column_and_alias() -> None:
    for sql in (
        "SELECT missing_col FROM analytics.orders",
        "SELECT o.missing_col FROM analytics.orders AS o",
        "SELECT nope.order_id FROM analytics.orders",
        "SELECT unknown FROM analytics.orders",
    ):
        with pytest.raises(GuardrailRejection) as exc_info:
            validate_sql(sql, _snapshot())
        assert exc_info.value.code is GuardrailRejectionCode.UNKNOWN_IDENTIFIER
        assert exc_info.value.report is not None


def test_schema_qualification_accepts_joins_ctes_subqueries_and_aliases() -> None:
    sql = (
        "WITH recent AS (SELECT order_id, customer_id FROM analytics.orders) "
        "SELECT r.order_id, p.product_id, count(*) AS n "
        "FROM recent AS r "
        "JOIN analytics.products AS p ON p.product_id = r.order_id "
        "WHERE r.customer_id IN (SELECT customer_id FROM analytics.orders) "
        "GROUP BY r.order_id, p.product_id ORDER BY n DESC"
    )

    validated = validate_sql(sql, _snapshot(), max_rows=20)

    assert "LIMIT 20" in validated.sql
    check = next(c for c in validated.report.checks if c.name == "schema_qualification")
    assert check.status is CheckStatus.PASS


def test_schema_qualification_is_advisory_for_unresolvable_construct() -> None:
    validated = validate_sql(
        "WITH x AS (SELECT * FROM analytics.orders) SELECT x.some_col FROM x",
        _snapshot(),
        max_rows=10,
    )

    check = next(c for c in validated.report.checks if c.name == "schema_qualification")
    assert check.status is CheckStatus.ADVISORY


def test_post_serialization_pglast_check_rejects_invalid_output(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(engine_module, "serialize_from_ast", lambda tree: "SELECT FROM WHERE")

    with pytest.raises(GuardrailRejection) as exc_info:
        validate_sql("SELECT 1", _snapshot())

    assert exc_info.value.code is GuardrailRejectionCode.SERIALIZATION_ERROR
    assert exc_info.value.report is not None
    assert (
        exc_info.value.report.checks[-1].name == "serialize_from_ast"
        or exc_info.value.report.checks[-1].status is CheckStatus.FAIL
    )


def test_validated_sql_cannot_be_forged_by_raw_string_or_wrong_token() -> None:
    with pytest.raises(TypeError):
        ValidatedSQL("SELECT 1")  # type: ignore[call-arg]

    with pytest.raises(TypeError):
        ValidatedSQL(_token=object(), sql="SELECT 1", report=GuardrailReport())

    with pytest.raises(TypeError):
        ValidatedSQL(sql="SELECT 1", report=GuardrailReport())  # type: ignore[call-arg]


def test_policy_rejection_attaches_structured_report() -> None:
    with pytest.raises(GuardrailRejection) as exc_info:
        validate_sql("SELECT pg_sleep(5) FROM analytics.orders", _snapshot())

    rejection = exc_info.value
    assert rejection.code is GuardrailRejectionCode.FORBIDDEN_FUNCTION
    assert rejection.report is not None
    assert rejection.report.checks[-1].status is CheckStatus.FAIL
    payload = rejection.report.to_dict()
    assert payload["checks"][-1]["status"] == "fail"


def test_generate_series_is_flagged_in_report() -> None:
    validated = validate_sql("SELECT generate_series(1, 5)", _snapshot(), max_rows=10)

    assert "cost_review: function generate_series" in validated.report.cost_flags
    assert any(check.status is CheckStatus.WARNING for check in validated.report.checks)
