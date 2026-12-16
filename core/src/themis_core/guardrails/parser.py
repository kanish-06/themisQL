"""PostgreSQL parsing with sqlglot and a pglast statement cross-check.

This module is pure: it performs no network or database I/O.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import cast

import pglast
import sqlglot
from sqlglot import exp

from themis_core.guardrails.models import GuardrailRejection, GuardrailRejectionCode

SELECT_AST_TYPES: tuple[type[exp.Expression], ...] = (
    exp.Select,
    exp.Union,
    exp.Intersect,
    exp.Except,
)

_SQLGLOT_TO_PGLAST: dict[type[exp.Expression], str] = {
    exp.Select: "SelectStmt",
    exp.Union: "SelectStmt",
    exp.Intersect: "SelectStmt",
    exp.Except: "SelectStmt",
    exp.Insert: "InsertStmt",
    exp.Update: "UpdateStmt",
    exp.Delete: "DeleteStmt",
    exp.Merge: "MergeStmt",
    exp.Create: "CreateStmt",
    exp.Drop: "DropStmt",
    exp.Alter: "AlterTableStmt",
    exp.TruncateTable: "TruncateStmt",
    exp.Copy: "CopyStmt",
    exp.Set: "VariableSetStmt",
    exp.Transaction: "TransactionStmt",
    exp.Commit: "TransactionStmt",
    exp.Rollback: "TransactionStmt",
}


@dataclass(frozen=True, slots=True)
class ParsedQuery:
    """The canonical sqlglot AST plus parser cross-check metadata."""

    tree: exp.Expression
    sqlglot_statement_type: str
    pglast_statement_type: str
    statement_count: int


def parse_and_cross_check(sql: str, *, dialect: str = "postgres") -> ParsedQuery:
    """Parse with sqlglot, strip comments, and cross-check with libpg_query.

    Any parse failure, statement-count disagreement, or statement-type
    disagreement is a hard rejection.
    """

    if not sql.strip():
        raise GuardrailRejection(
            GuardrailRejectionCode.PARSE_ERROR,
            "SQL is empty or whitespace-only",
        )

    try:
        parsed = sqlglot.parse(sql, read=dialect)
    except Exception as exc:  # sqlglot raises several ParseError subclasses/tokenizer errors
        raise GuardrailRejection(
            GuardrailRejectionCode.PARSE_ERROR,
            f"sqlglot could not parse SQL: {_first_line(exc)}",
        ) from exc

    statements = [
        cast(exp.Expression, statement)
        for statement in parsed
        if statement is not None and not isinstance(statement, exp.Semicolon)
    ]
    if not statements:
        raise GuardrailRejection(
            GuardrailRejectionCode.PARSE_ERROR,
            "sqlglot produced no statements",
        )

    try:
        pg_statements = pglast.parse_sql(sql)
    except Exception as exc:
        raise GuardrailRejection(
            GuardrailRejectionCode.PARSE_ERROR,
            f"pglast could not parse SQL: {_first_line(exc)}",
        ) from exc

    if len(statements) != len(pg_statements):
        raise GuardrailRejection(
            GuardrailRejectionCode.CROSS_CHECK_MISMATCH,
            (
                "parser cross-check disagreed on statement count: "
                f"sqlglot={len(statements)} pglast={len(pg_statements)}"
            ),
        )

    if len(statements) != 1:
        raise GuardrailRejection(
            GuardrailRejectionCode.MULTIPLE_STATEMENTS,
            f"expected exactly one SQL statement, found {len(statements)}",
        )

    tree = statements[0]
    _strip_comments(tree)
    sqlglot_type = type(tree).__name__
    pglast_type = type(pg_statements[0].stmt).__name__
    if not _types_agree(tree, pglast_type):
        raise GuardrailRejection(
            GuardrailRejectionCode.CROSS_CHECK_MISMATCH,
            (
                "parser cross-check disagreed on statement type: "
                f"sqlglot={sqlglot_type} pglast={pglast_type}"
            ),
        )

    return ParsedQuery(
        tree=tree,
        sqlglot_statement_type=sqlglot_type,
        pglast_statement_type=pglast_type,
        statement_count=1,
    )


def verify_pglast_output(sql: str) -> None:
    """Ensure serialized AST output re-parses as exactly one SELECT in both parsers."""

    try:
        sqlglot_statements = [
            statement
            for statement in sqlglot.parse(sql, read="postgres")
            if statement is not None and not isinstance(statement, exp.Semicolon)
        ]
    except Exception as exc:
        raise GuardrailRejection(
            GuardrailRejectionCode.SERIALIZATION_ERROR,
            f"serialized SQL failed sqlglot parsing: {_first_line(exc)}",
        ) from exc
    if len(sqlglot_statements) != 1:
        raise GuardrailRejection(
            GuardrailRejectionCode.SERIALIZATION_ERROR,
            f"serialized SQL parsed as {len(sqlglot_statements)} sqlglot statements, expected 1",
        )
    if not isinstance(sqlglot_statements[0], SELECT_AST_TYPES):
        raise GuardrailRejection(
            GuardrailRejectionCode.SERIALIZATION_ERROR,
            (
                "serialized SQL root is not a SELECT statement: "
                f"sqlglot={type(sqlglot_statements[0]).__name__}"
            ),
        )

    try:
        statements = pglast.parse_sql(sql)
    except Exception as exc:
        raise GuardrailRejection(
            GuardrailRejectionCode.SERIALIZATION_ERROR,
            f"serialized SQL failed pglast parsing: {_first_line(exc)}",
        ) from exc
    if len(statements) != 1:
        raise GuardrailRejection(
            GuardrailRejectionCode.SERIALIZATION_ERROR,
            f"serialized SQL parsed as {len(statements)} statements, expected 1",
        )
    root_type = type(statements[0].stmt).__name__
    if root_type != "SelectStmt":
        raise GuardrailRejection(
            GuardrailRejectionCode.SERIALIZATION_ERROR,
            f"serialized SQL root is not a SELECT statement: pglast={root_type}",
        )


def _strip_comments(tree: exp.Expression) -> None:
    for node in tree.walk():
        if node.comments:
            node.comments = None


def _types_agree(tree: exp.Expression, pglast_type: str) -> bool:
    is_select = isinstance(tree, SELECT_AST_TYPES)
    if is_select:
        return pglast_type == "SelectStmt"
    if pglast_type == "SelectStmt":
        return False
    expected = _SQLGLOT_TO_PGLAST.get(type(tree))
    if expected is not None:
        return pglast_type == expected
    # For command families without a one-to-one mapping, require any non-SELECT
    # statement to stay non-SELECT. Downstream root checks reject it anyway.
    return True


def _first_line(exc: Exception) -> str:
    text = str(exc).strip()
    line = text.splitlines()[0] if text else type(exc).__name__
    return line[:300]
