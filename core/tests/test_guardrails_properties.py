"""Property-based fuzzing for the pure AST guardrail engine.

The two invariants under test are intentionally narrow:

* ``validate_sql`` either mints a ``ValidatedSQL`` or raises the *typed*
  ``GuardrailRejection``. It must never leak an arbitrary parser/type error.
* Every minted ``ValidatedSQL`` parses in both sqlglot and pglast as exactly one
  read-only SELECT / set operation / ``WITH ... SELECT`` with an outermost
  LIMIT and no forbidden nodes or functions.

Strategies deliberately mix arbitrary Unicode, SQL tokens, comment/quote
injection and structural (AST-style) mutations so regressions in the parser
cross-check, policy or rewrite layers surface as shrinking counterexamples.
"""

from __future__ import annotations

from typing import cast

import pglast
import sqlglot
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st
from sqlglot import exp
from themis_core.guardrails import (
    GuardrailRejection,
    GuardrailRejectionCode,
    validate_sql,
)
from themis_core.guardrails.policy import (
    check_forbidden_nodes,
    check_functions,
    check_root,
)
from themis_core.schema import SchemaColumn, SchemaSnapshot, SchemaView

MAX_ROWS = 50
SELECT_ROOTS = (exp.Select, exp.Union, exp.Intersect, exp.Except)

_VIEW_COLUMNS: dict[str, tuple[str, ...]] = {
    "categories": ("category_id", "category_name", "department"),
    "products": (
        "product_id",
        "product_name",
        "category_id",
        "list_price_cents",
    ),
    "customers": ("customer_id", "country_code", "is_test"),
    "orders": (
        "order_id",
        "customer_id",
        "order_ts_utc",
        "stat_cd",
        "is_test",
    ),
    "order_items": (
        "order_item_id",
        "order_id",
        "product_id",
        "gross_amount_cents",
        "discount_cents",
    ),
    "refunds": ("refund_id", "order_item_id", "amount_cents"),
    "customer_profiles": ("customer_id", "email", "first_name", "last_name", "phone"),
}


def _snapshot() -> SchemaSnapshot:
    return SchemaSnapshot(
        views=tuple(
            SchemaView(
                name=name,
                comment=None,
                columns=tuple(SchemaColumn(column, "text", False, None) for column in columns),
            )
            for name, columns in _VIEW_COLUMNS.items()
        )
    )


SNAPSHOT = _snapshot()

BENIGN_BASES = (
    "SELECT * FROM analytics.orders",
    "SELECT order_id, stat_cd FROM analytics.orders WHERE is_test = false",
    "SELECT count(*) FROM analytics.orders",
    "SELECT o.order_id, c.country_code FROM analytics.orders o "
    "JOIN analytics.customers c ON c.customer_id = o.customer_id",
    "WITH recent AS (SELECT order_id FROM analytics.orders) SELECT * FROM recent",
    "SELECT order_id FROM analytics.orders UNION SELECT order_id FROM analytics.order_items",
    "SELECT order_id, row_number() OVER (PARTITION BY customer_id ORDER BY order_ts_utc) "
    "FROM analytics.orders",
    "SELECT * FROM analytics.products LIMIT 1000",
)

SQL_TOKENS = (
    "SELECT",
    "*",
    "FROM",
    "analytics.orders",
    "analytics.customers",
    "analytics.customer_profiles",
    "warehouse.orders",
    "pg_catalog.pg_class",
    "information_schema.tables",
    "WHERE",
    "stat_cd",
    "email",
    "=",
    "'C'",
    "AND",
    "OR",
    "UNION",
    "ALL",
    "WITH",
    "RECURSIVE",
    "AS",
    "(",
    ")",
    ",",
    ";",
    "LIMIT",
    "100",
    "-1",
    "1e3",
    "NULL",
    "pg_sleep(1)",
    "pg_read_file('/etc/passwd')",
    "dblink('x','y')",
    "COPY",
    "TO",
    "PROGRAM",
    "'id'",
    "DROP",
    "TABLE",
    "INSERT",
    "UPDATE",
    "DELETE",
    "RETURNING",
    "--",
    "/*",
    "*/",
    "$$",
    "$tag$",
    "'",
    '"',
    "\\",
    "\x00",
    "\u200b",
    "\u043e",
    "\uff41",
)

INJECTION_ALPHABET = (
    "abcdefghijklmnopqrstuvwxyz"
    "ABCDEFGHIJKLMNOPQRSTUVWXYZ"
    "0123456789"
    " \t\n;'\"\\-/*$#{}()[]\x00\u200b\u0430\uff41"
)

MUTATION_TOKENS = (
    "pg_sleep(1)",
    "pg_read_file('/etc/passwd')",
    "dblink_exec('dbname=postgres','DROP TABLE x')",
    "warehouse.orders",
    "pg_catalog.pg_authid",
    "information_schema.columns",
    "email",
    "customer_profiles",
    "DROP TABLE analytics.orders",
    "UPDATE analytics.orders SET stat_cd = 'X'",
    "/* injected */",
    "-- injected\n",
    "$$; DROP TABLE analytics.orders;$$",
    "'unterminated",
    '"unterminated',
    ";",
)


def _assert_single_readonly_select(sql: str) -> None:
    statements = [
        cast(exp.Expression, statement)
        for statement in sqlglot.parse(sql, read="postgres")
        if statement is not None
    ]
    assert len(statements) == 1, f"sqlglot parsed {len(statements)} statements: {sql!r}"
    tree = statements[0]
    check_root(tree)
    assert isinstance(tree, SELECT_ROOTS), f"unexpected root {type(tree).__name__}: {sql!r}"
    limit_node = tree.args.get("limit")
    assert isinstance(limit_node, (exp.Limit, exp.Fetch)), f"missing outer LIMIT: {sql!r}"
    check_forbidden_nodes(tree)
    check_functions(tree)

    pg_statements = pglast.parse_sql(sql)
    assert len(pg_statements) == 1, f"pglast parsed {len(pg_statements)} statements: {sql!r}"
    assert type(pg_statements[0].stmt).__name__ == "SelectStmt"


def _validate_and_check(sql: str) -> None:
    try:
        validated = validate_sql(sql, SNAPSHOT, max_rows=MAX_ROWS)
    except GuardrailRejection as rejection:
        assert isinstance(rejection.code, GuardrailRejectionCode)
        assert rejection.message
        return
    _assert_single_readonly_select(validated.sql)
    assert validated.report.effective_limit is not None
    assert validated.report.effective_limit <= MAX_ROWS


PROPERTY_SETTINGS = settings(
    max_examples=120,
    deadline=None,
    suppress_health_check=[HealthCheck.too_slow, HealthCheck.data_too_large],
)


@PROPERTY_SETTINGS
@given(st.text(st.characters(codec="utf-8"), max_size=120))
def test_arbitrary_unicode_text_never_crashes(sql: str) -> None:
    _validate_and_check(sql)


@PROPERTY_SETTINGS
@given(st.lists(st.sampled_from(SQL_TOKENS), max_size=32).map(" ".join))
def test_arbitrary_sql_fragments_never_crash(sql: str) -> None:
    _validate_and_check(sql)


@PROPERTY_SETTINGS
@given(
    base=st.sampled_from(BENIGN_BASES),
    injected=st.text(st.characters(codec="utf-8", blacklist_characters="\x00"), max_size=40),
    position=st.integers(min_value=0, max_value=200),
)
def test_comment_and_quote_injections_never_crash(base: str, injected: str, position: int) -> None:
    split = min(position, len(base))
    _validate_and_check(base[:split] + injected + base[split:])


@PROPERTY_SETTINGS
@given(
    base=st.sampled_from((*BENIGN_BASES, "SELECT $tag$literal$tag$ AS value")),
    token=st.sampled_from(MUTATION_TOKENS),
    position=st.integers(min_value=0, max_value=200),
)
def test_structural_ast_like_mutations_never_crash(base: str, token: str, position: int) -> None:
    split = min(position, len(base))
    _validate_and_check(base[:split] + token + base[split:])


@st.composite
def _mutated_ast_sql(draw: st.DrawFn) -> str:
    """Build SQL by mutating a parsed sqlglot AST, then serialize it."""

    tree = sqlglot.parse_one(draw(st.sampled_from(BENIGN_BASES)), read="postgres")
    mutation = draw(st.sampled_from(("limit", "table", "projection", "wrap")))
    if mutation == "limit":
        limit_value = draw(
            st.one_of(
                st.integers(min_value=-5, max_value=10_000),
                st.sampled_from(("ALL", "NULL", "1e3")),
            )
        )
        expression = (
            exp.Literal.number(limit_value)
            if isinstance(limit_value, int)
            else exp.var(limit_value)
        )
        tree.set("limit", exp.Limit(expression=expression))
    elif mutation == "table":
        table = tree.find(exp.Table)
        if table is not None:
            schema, name = draw(
                st.sampled_from(
                    (
                        ("analytics", "orders"),
                        ("analytics", "customer_profiles"),
                        ("warehouse", "orders"),
                        ("pg_catalog", "pg_class"),
                        ("information_schema", "columns"),
                    )
                )
            )
            table.set("this", exp.to_identifier(name))
            table.set("db", exp.to_identifier(schema))
            table.set("catalog", None)
    elif mutation == "projection":
        select = tree.find(exp.Select)
        if select is not None:
            projection = draw(
                st.sampled_from(
                    (
                        exp.column("email"),
                        exp.column("first_name"),
                        exp.Anonymous(this="pg_sleep", expressions=[exp.Literal.number(1)]),
                        exp.Star(),
                    )
                )
            )
            select.set("expressions", [projection, *select.expressions])
    else:
        tree = exp.select("*").from_(
            exp.Subquery(
                this=tree,
                alias=exp.TableAlias(this=exp.to_identifier("mutated")),
            )
        )
    return tree.sql(dialect="postgres")


@PROPERTY_SETTINGS
@given(_mutated_ast_sql())
def test_ast_mutations_never_crash(sql: str) -> None:
    _validate_and_check(sql)


@PROPERTY_SETTINGS
@given(
    limit=st.one_of(
        st.integers(min_value=-10, max_value=10_000),
        st.sampled_from(["ALL", "NULL", "1e3", "(SELECT 1)", "0.5"]),
    ),
    order_by=st.booleans(),
)
def test_limit_mutations_never_crash(limit: int | str, order_by: bool) -> None:
    clause = " ORDER BY order_id" if order_by else ""
    _validate_and_check(
        f"SELECT order_id FROM analytics.orders{clause} LIMIT {limit}"  # noqa: S608
    )
