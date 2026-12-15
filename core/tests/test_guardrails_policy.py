import pytest
from sqlglot import exp
from themis_core.guardrails.models import CheckStatus, GuardrailRejection, GuardrailRejectionCode
from themis_core.guardrails.parser import parse_and_cross_check
from themis_core.guardrails.policy import (
    GuardrailPolicy,
    check_forbidden_nodes,
    check_functions,
    check_pii_columns,
    check_relations,
    check_root,
)
from themis_core.schema import SchemaColumn, SchemaSnapshot, SchemaView


def _snapshot() -> SchemaSnapshot:
    return SchemaSnapshot(
        views=(
            SchemaView(
                name="orders",
                comment=None,
                columns=(
                    SchemaColumn("order_id", "bigint", True, None),
                    SchemaColumn("customer_id", "bigint", True, None),
                    SchemaColumn("stat_cd", "character(1)", True, None),
                ),
            ),
            SchemaView(
                name="customers",
                comment=None,
                columns=(
                    SchemaColumn("customer_id", "bigint", True, None),
                    SchemaColumn("email", "text", False, None),
                ),
            ),
        )
    )


def _tree(sql: str) -> exp.Expression:
    return parse_and_cross_check(sql).tree


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT 1",
        "SELECT order_id FROM analytics.orders",
        "SELECT order_id FROM analytics.orders UNION ALL SELECT customer_id FROM analytics.orders",
        "WITH o AS (SELECT order_id FROM analytics.orders) SELECT order_id FROM o",
    ],
)
def test_allows_root_select_setop_and_select_cte(sql: str) -> None:
    check = check_root(_tree(sql))

    assert check.status is CheckStatus.PASS


@pytest.mark.parametrize(
    "sql",
    [
        "INSERT INTO analytics.orders VALUES (1)",
        "UPDATE analytics.orders SET stat_cd = 'X'",
        "DELETE FROM analytics.orders",
        "DROP VIEW analytics.orders",
        "CREATE TABLE analytics.x (id int)",
        "COPY (SELECT 1) TO PROGRAM 'id'",
        "SET statement_timeout = 0",
        "BEGIN",
        "SELECT * INTO analytics.x FROM analytics.orders",
        "SELECT * FROM analytics.orders FOR UPDATE",
        "WITH x AS (DELETE FROM analytics.orders RETURNING *) SELECT * FROM x",
    ],
)
def test_rejects_forbidden_nodes_or_roots(sql: str) -> None:
    with pytest.raises(GuardrailRejection) as exc_info:
        tree = _tree(sql)
        check_root(tree)
        check_forbidden_nodes(tree)

    assert exc_info.value.code in {
        GuardrailRejectionCode.FORBIDDEN_NODE,
        GuardrailRejectionCode.FORBIDDEN_STATEMENT,
    }


def test_allows_function_allowlist_and_blocks_denylist() -> None:
    findings = check_functions(
        _tree(
            "SELECT count(*), date_trunc('day', now()), row_number() OVER () FROM analytics.orders"
        )
    )
    assert findings.checks[0].status is CheckStatus.PASS

    for sql in (
        "SELECT pg_sleep(1)",
        "SELECT pg_read_file('/etc/passwd')",
        "SELECT lo_import('/etc/passwd')",
        "SELECT dblink('host=x', 'SELECT 1')",
        "SELECT set_config('x', 'y', false)",
        "SELECT pg_terminate_backend(1)",
        "SELECT some_unknown_function(1)",
    ):
        with pytest.raises(GuardrailRejection) as exc_info:
            check_functions(_tree(sql))
        assert exc_info.value.code is GuardrailRejectionCode.FORBIDDEN_FUNCTION


def test_generate_series_is_allowed_but_flagged_for_cost_review() -> None:
    findings = check_functions(_tree("SELECT generate_series(1, 3)"))

    assert findings.checks[0].status is CheckStatus.WARNING
    assert findings.cost_flags == ("cost_review: function generate_series",)


def test_relation_policy_allows_analytics_and_cte_scoping() -> None:
    tree = _tree(
        "WITH orders AS (SELECT order_id FROM analytics.orders) SELECT order_id FROM orders"
    )
    findings = check_relations(tree, _snapshot())

    assert findings.relations == (("analytics", "orders"),)
    assert findings.checks[0].status is CheckStatus.PASS


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT * FROM pg_catalog.pg_class",
        "SELECT * FROM information_schema.tables",
        "SELECT * FROM pg_toast.pg_toast_1",
        "SELECT * FROM warehouse.orders",
        "SELECT * FROM analytics.secrets",
        "SELECT * FROM pg_class",
        "SELECT * FROM not_a_view",
    ],
)
def test_relation_policy_blocks_catalogs_unknown_and_outside_schemas(sql: str) -> None:
    with pytest.raises(GuardrailRejection) as exc_info:
        check_relations(_tree(sql), _snapshot())

    assert exc_info.value.code is GuardrailRejectionCode.FORBIDDEN_RELATION


def test_pii_columns_and_wildcards_are_blocked() -> None:
    for sql in (
        "SELECT email FROM analytics.customers",
        "SELECT c.email FROM analytics.customers AS c",
        "SELECT * FROM analytics.customers",
    ):
        with pytest.raises(GuardrailRejection) as exc_info:
            check_pii_columns(_tree(sql), _snapshot())
        assert exc_info.value.code is GuardrailRejectionCode.PII_COLUMN


def test_policy_can_extend_pii_columns() -> None:
    policy = GuardrailPolicy(pii_columns=frozenset({"stat_cd"}))

    with pytest.raises(GuardrailRejection) as exc_info:
        check_pii_columns(_tree("SELECT stat_cd FROM analytics.orders"), _snapshot(), policy)

    assert exc_info.value.code is GuardrailRejectionCode.PII_COLUMN
