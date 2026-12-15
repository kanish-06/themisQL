"""Guardrail engine entry point: validate, rewrite and mint ValidatedSQL."""

from __future__ import annotations

from themis_core.guardrails.models import (
    CheckStatus,
    GuardrailCheck,
    GuardrailRejection,
    GuardrailRejectionCode,
    GuardrailReport,
)
from themis_core.guardrails.parser import (
    parse_and_cross_check,
    verify_pglast_output,
)
from themis_core.guardrails.policy import (
    GuardrailPolicy,
    check_forbidden_nodes,
    check_functions,
    check_pii_columns,
    check_relations,
    check_root,
)
from themis_core.guardrails.rewrite import rewrite_limit, serialize_from_ast
from themis_core.guardrails.schema_check import check_schema_qualification
from themis_core.schema import SchemaSnapshot

_VALIDATION_TOKEN = object()

_FAILED_CHECK_NAMES: dict[GuardrailRejectionCode, str] = {
    GuardrailRejectionCode.PARSE_ERROR: "parse",
    GuardrailRejectionCode.CROSS_CHECK_MISMATCH: "pglast_cross_check",
    GuardrailRejectionCode.MULTIPLE_STATEMENTS: "single_statement",
    GuardrailRejectionCode.FORBIDDEN_STATEMENT: "root_statement",
    GuardrailRejectionCode.FORBIDDEN_NODE: "forbidden_nodes",
    GuardrailRejectionCode.FORBIDDEN_FUNCTION: "function_policy",
    GuardrailRejectionCode.FORBIDDEN_RELATION: "relation_policy",
    GuardrailRejectionCode.PII_COLUMN: "pii_columns",
    GuardrailRejectionCode.UNKNOWN_IDENTIFIER: "schema_qualification",
    GuardrailRejectionCode.INVALID_LIMIT: "limit_rewrite",
    GuardrailRejectionCode.SERIALIZATION_ERROR: "serialize_from_ast",
}


class ValidatedSQL:
    """Opaque SQL string minted only by :func:`validate_sql`.

    Construction requires the module-private token, so raw strings cannot bypass
    the guardrail engine and reach :func:`themis_core.executor.execute_readonly`.
    """

    __slots__ = ("_report", "_sql")

    def __init__(
        self,
        *,
        _token: object,
        sql: str,
        report: GuardrailReport,
    ) -> None:
        if _token is not _VALIDATION_TOKEN:
            raise TypeError("ValidatedSQL can only be minted by guardrails.engine.validate_sql")
        self._sql = sql
        self._report = report

    @property
    def sql(self) -> str:
        """The final AST-serialized SQL string safe for execution."""

        return self._sql

    @property
    def report(self) -> GuardrailReport:
        """Structured record of checks run and rewrites applied."""

        return self._report

    def __repr__(self) -> str:
        return "ValidatedSQL(<guarded>)"


def validate_sql(
    raw_sql: str,
    schema: SchemaSnapshot,
    *,
    max_rows: int = 200,
    policy: GuardrailPolicy | None = None,
) -> ValidatedSQL:
    """Run ordered guardrail checks and return a minted ``ValidatedSQL``.

    Raises :class:`GuardrailRejection` with a structured report on any policy
    failure. Pure function: no network or database I/O.
    """

    if max_rows < 1:
        raise ValueError("max_rows must be at least 1")

    active_policy = policy or GuardrailPolicy()
    report = GuardrailReport()
    try:
        parsed = parse_and_cross_check(raw_sql)
        report = report.with_check(
            GuardrailCheck(
                "parse_and_cross_check",
                CheckStatus.PASS,
                (
                    f"sqlglot={parsed.sqlglot_statement_type} "
                    f"pglast={parsed.pglast_statement_type} count={parsed.statement_count}"
                ),
            )
        )
        tree = parsed.tree

        report = report.with_check(check_root(tree))
        report = report.with_check(check_forbidden_nodes(tree))

        function_findings = check_functions(tree, active_policy)
        report = report.with_check(function_findings.checks[0])
        for flag in function_findings.cost_flags:
            report = report.with_cost_flag(flag)
        for warning in function_findings.warnings:
            report = report.with_warning(warning)

        relation_findings = check_relations(tree, schema, active_policy)
        report = report.with_check(relation_findings.checks[0])
        report = report.with_check(check_pii_columns(tree, schema, active_policy))
        report = report.with_check(check_schema_qualification(tree, schema))

        rewritten = rewrite_limit(tree, max_rows)
        report = report.with_check(rewritten.check)
        for rewrite in rewritten.rewrites:
            report = report.with_rewrite(rewrite)
        report = report.with_limits(
            original_limit=rewritten.original_limit,
            effective_limit=rewritten.effective_limit,
        )

        final_sql = serialize_from_ast(rewritten.tree)
        verify_pglast_output(final_sql)
        report = report.with_check(
            GuardrailCheck(
                "serialize_from_ast",
                CheckStatus.PASS,
                "serialized from rewritten sqlglot AST",
            )
        )
        report = report.with_check(
            GuardrailCheck(
                "post_serialization_pglast",
                CheckStatus.PASS,
                "final SQL parsed as one SELECT statement",
            )
        )
    except GuardrailRejection as exc:
        check_name = _FAILED_CHECK_NAMES.get(exc.code, "guardrail")
        failed_report = report.with_check(GuardrailCheck(check_name, CheckStatus.FAIL, exc.message))
        exc.report = failed_report
        raise

    return ValidatedSQL(
        _token=_VALIDATION_TOKEN,
        sql=final_sql,
        report=report,
    )
