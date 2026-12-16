"""AST policy checks: roots, forbidden nodes, functions, relations and PII."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass, field, replace
from typing import cast

from sqlglot import exp

from themis_core.guardrails.models import (
    CheckStatus,
    GuardrailCheck,
    GuardrailRejection,
    GuardrailRejectionCode,
)
from themis_core.schema import SchemaSnapshot

DEFAULT_ALLOWED_SCHEMAS: tuple[str, ...] = ("analytics",)
DEFAULT_BLOCKED_SCHEMAS: tuple[str, ...] = ("pg_catalog", "information_schema", "pg_toast")

DEFAULT_PII_COLUMNS: frozenset[str] = frozenset(
    {
        "email",
        "email_address",
        "first_name",
        "last_name",
        "full_name",
        "customer_name",
        "phone",
        "phone_number",
        "mobile",
        "address",
        "address_line_1",
        "address_line_2",
        "street_address",
        "postal_code",
        "zip_code",
        "date_of_birth",
        "dob",
        "ssn",
        "social_security_number",
        "password",
        "password_hash",
        "ip_address",
        "credit_card",
        "card_number",
    }
)

DEFAULT_BLOCKED_FUNCTIONS: frozenset[str] = frozenset(
    {
        "pg_sleep",
        "pg_read_file",
        "pg_read_binary_file",
        "pg_ls_dir",
        "pg_ls_logdir",
        "pg_ls_waldir",
        "pg_ls_tmpdir",
        "pg_ls_archive_statusdir",
        "pg_stat_file",
        "pg_reload_conf",
        "pg_rotate_logfile",
        "pg_terminate_backend",
        "pg_cancel_backend",
        "pg_kill_backend",
        "set_config",
        "pg_advisory_lock",
        "pg_advisory_lock_shared",
        "pg_advisory_xact_lock",
        "pg_advisory_xact_lock_shared",
        "pg_try_advisory_lock",
        "pg_try_advisory_xact_lock",
        "pg_notify",
        "txid_current",
        "pg_current_xact_id",
        "query_to_xml",
        "database_to_xml",
        "table_to_xml",
        "schema_to_xml",
        "cursor_to_xml",
    }
)

DEFAULT_ALLOWED_FUNCTIONS: frozenset[str] = frozenset(
    {
        # Aggregates
        "count",
        "sum",
        "avg",
        "min",
        "max",
        "string_agg",
        "array_agg",
        "bool_and",
        "bool_or",
        "every",
        "bit_and",
        "bit_or",
        "bit_xor",
        "stddev",
        "stddev_pop",
        "stddev_samp",
        "variance",
        "var_pop",
        "var_samp",
        "percentile_cont",
        "percentile_disc",
        "mode",
        "json_agg",
        "jsonb_agg",
        "json_object_agg",
        "jsonb_object_agg",
        "corr",
        "covar_pop",
        "covar_samp",
        "regr_avgx",
        "regr_avgy",
        "regr_count",
        "regr_intercept",
        "regr_r2",
        "regr_slope",
        "regr_sxx",
        "regr_sxy",
        "regr_syy",
        # Scalar, conditional and string
        "coalesce",
        "nullif",
        "greatest",
        "least",
        "abs",
        "ceil",
        "ceiling",
        "floor",
        "round",
        "trunc",
        "power",
        "pow",
        "sqrt",
        "exp",
        "ln",
        "log",
        "mod",
        "sign",
        "concat",
        "concat_ws",
        "lower",
        "upper",
        "initcap",
        "trim",
        "ltrim",
        "rtrim",
        "btrim",
        "length",
        "char_length",
        "substring",
        "substr",
        "left",
        "right",
        "replace",
        "split_part",
        "strpos",
        "position",
        "regexp_replace",
        "regexp_match",
        "regexp_matches",
        "regexp_split_to_array",
        "lpad",
        "rpad",
        "pad",
        "md5",
        # Date and time
        "date_trunc",
        "date_part",
        "extract",
        "age",
        "make_date",
        "make_timestamp",
        "make_interval",
        "date_bin",
        "to_char",
        "to_date",
        "to_timestamp",
        "to_number",
        "now",
        "current_date",
        "current_time",
        "current_timestamp",
        "localtimestamp",
        "localtime",
        "isfinite",
        "justify_days",
        "justify_hours",
        "justify_interval",
        "timezone",
        # Window functions
        "row_number",
        "rank",
        "dense_rank",
        "percent_rank",
        "cume_dist",
        "ntile",
        "lag",
        "lead",
        "first_value",
        "last_value",
        "nth_value",
        # Cost-flagged generator (allowed but reviewed by the cost gate)
        "generate_series",
    }
)

# sqlglot models many non-call SQL constructs as ``exp.Func`` subclasses
# (operators, casts, CASE, EXISTS, ARRAY[...]). They are expressions, not
# function calls, so the strict function allowlist must skip them.
_NON_CALLABLE_FUNCS: tuple[type[exp.Expression], ...] = tuple(
    cast(type[exp.Expression], node_type)
    for node_type in (
        getattr(exp, name, None)
        for name in (
            "And",
            "Or",
            "Xor",
            "Cast",
            "TryCast",
            "Case",
            "If",
            "Exists",
            "Array",
            "Collate",
            "Negative",
        )
    )
    if isinstance(node_type, type) and issubclass(node_type, exp.Func)
)

_FUNCTION_ALIASES: dict[str, str] = {
    "timestamptrunc": "date_trunc",
    "timetostr": "to_char",
    "strtodate": "to_date",
    "strtotime": "to_timestamp",
    "datefromparts": "make_date",
    "makeinterval": "make_interval",
    "groupconcat": "string_agg",
    "logicaland": "bool_and",
    "logicalor": "bool_or",
    "jsonarrayagg": "json_agg",
    "js_o_n_array_agg": "json_agg",
    "strposition": "strpos",
    "explodinggenerateseries": "generate_series",
    "generateseries": "generate_series",
    "pow": "power",
    "ceil": "ceil",
    "pad": "pad",
    "currenttimestamp": "current_timestamp",
    "currentdate": "current_date",
    "currenttime": "current_time",
    "localtimestamp": "localtimestamp",
}

_FORBIDDEN_NODE_TYPES: tuple[type[exp.Expression], ...] = tuple(
    node_type
    for node_type in (
        getattr(exp, name, None)
        for name in (
            "Insert",
            "Update",
            "Delete",
            "Merge",
            "Create",
            "Drop",
            "Alter",
            "TruncateTable",
            "RenameTable",
            "Grant",
            "Revoke",
            "Comment",
            "Copy",
            "Set",
            "Transaction",
            "Commit",
            "Rollback",
            "Use",
            "Command",
            "Into",
            "Lock",
            "Returning",
            "Analyze",
            "Vacuum",
            "LoadData",
        )
    )
    if isinstance(node_type, type) and issubclass(node_type, exp.Expression)
)


@dataclass(frozen=True, slots=True)
class GuardrailPolicy:
    """Configurable allow-lists for the pure guardrail engine."""

    allowed_schemas: tuple[str, ...] = DEFAULT_ALLOWED_SCHEMAS
    blocked_schemas: tuple[str, ...] = DEFAULT_BLOCKED_SCHEMAS
    allowed_functions: frozenset[str] = DEFAULT_ALLOWED_FUNCTIONS
    blocked_functions: frozenset[str] = DEFAULT_BLOCKED_FUNCTIONS
    pii_columns: frozenset[str] = DEFAULT_PII_COLUMNS
    cost_flagged_functions: frozenset[str] = frozenset({"generate_series"})
    blocked_function_prefixes: tuple[str, ...] = ("lo_", "dblink", "pg_stat_get_", "txid_")
    blocked_pii_relations: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class PolicyFindings:
    """Checks, warnings, cost flags and discovered relations from policy walk."""

    checks: tuple[GuardrailCheck, ...] = ()
    cost_flags: tuple[str, ...] = ()
    warnings: tuple[str, ...] = ()
    relations: tuple[tuple[str | None, str], ...] = ()
    function_names: tuple[str, ...] = field(default_factory=tuple)


def check_root(tree: exp.Expression) -> GuardrailCheck:
    """Require root SELECT, set operation, or WITH ending in SELECT."""

    from themis_core.guardrails.parser import SELECT_AST_TYPES

    if not isinstance(tree, SELECT_AST_TYPES):
        raise GuardrailRejection(
            GuardrailRejectionCode.FORBIDDEN_STATEMENT,
            f"only SELECT queries are allowed, found {type(tree).__name__}",
        )
    return GuardrailCheck("root_statement", CheckStatus.PASS, type(tree).__name__)


def check_forbidden_nodes(tree: exp.Expression) -> GuardrailCheck:
    """Reject DML, DDL, COPY, SET/transaction commands, SELECT INTO and locks."""

    for node in tree.walk():
        if isinstance(node, _FORBIDDEN_NODE_TYPES):
            raise GuardrailRejection(
                GuardrailRejectionCode.FORBIDDEN_NODE,
                f"forbidden SQL construct: {type(node).__name__}",
            )
        if isinstance(node, exp.Select):
            locks = node.args.get("locks")
            if locks:
                raise GuardrailRejection(
                    GuardrailRejectionCode.FORBIDDEN_NODE,
                    "locking clauses such as FOR UPDATE are not allowed",
                )
        if isinstance(node, exp.CTE) and not isinstance(
            node.this,
            (
                exp.Select,
                exp.Union,
                exp.Intersect,
                exp.Except,
                exp.Subquery,
                exp.Values,
            ),
        ):
            raise GuardrailRejection(
                GuardrailRejectionCode.FORBIDDEN_NODE,
                "data-modifying or non-query CTE is not allowed",
            )
    return GuardrailCheck("forbidden_nodes", CheckStatus.PASS, "none found")


def function_name(node: exp.Func) -> str:
    """Return a normalized PostgreSQL-style function name for a sqlglot node."""

    class_key = type(node).__name__.lower()
    if isinstance(node, exp.Anonymous):
        lowered = str(node.this).lower()
    else:
        lowered = (node.sql_name() or type(node).__name__).lower()
    if class_key in _FUNCTION_ALIASES:
        return _FUNCTION_ALIASES[class_key]
    return _FUNCTION_ALIASES.get(lowered, lowered)


def check_functions(
    tree: exp.Expression,
    policy: GuardrailPolicy | None = None,
) -> PolicyFindings:
    """Enforce strict function allowlist, denylist and generate_series flag."""

    active = policy or GuardrailPolicy()
    names: list[str] = []
    cost_flags: list[str] = []
    warnings: list[str] = []
    for node in tree.walk():
        if not isinstance(node, exp.Func) or isinstance(node, _NON_CALLABLE_FUNCS):
            continue
        name = function_name(node)
        if name in active.blocked_functions or name.startswith(active.blocked_function_prefixes):
            raise GuardrailRejection(
                GuardrailRejectionCode.FORBIDDEN_FUNCTION,
                f"forbidden function: {name}",
            )
        if name not in active.allowed_functions:
            raise GuardrailRejection(
                GuardrailRejectionCode.FORBIDDEN_FUNCTION,
                f"function is not on the allowlist: {name}",
            )
        names.append(name)
        if name in active.cost_flagged_functions:
            flag = f"cost_review: function {name}"
            if flag not in cost_flags:
                cost_flags.append(flag)
            warning = f"{name} flagged for cost review"
            if warning not in warnings:
                warnings.append(warning)

    status = CheckStatus.WARNING if cost_flags else CheckStatus.PASS
    detail = ", ".join(sorted(set(names))) if names else "none"
    return PolicyFindings(
        checks=(GuardrailCheck("function_policy", status, detail),),
        cost_flags=tuple(cost_flags),
        warnings=tuple(warnings),
        function_names=tuple(sorted(set(names))),
    )


def check_relations(
    tree: exp.Expression,
    schema: SchemaSnapshot,
    policy: GuardrailPolicy | None = None,
) -> PolicyFindings:
    """Enforce CTE-aware relation scoping and the analytics view allowlist."""

    active = policy or GuardrailPolicy()
    allowed_views = {view.name for view in schema.views}
    relations: list[tuple[str | None, str]] = []
    for table in iter_relations(tree):
        name = table.name
        schema_name = table.db or None
        if table.catalog:
            raise GuardrailRejection(
                GuardrailRejectionCode.FORBIDDEN_RELATION,
                f"cross-database relation is not allowed: {table.sql(dialect='postgres')}",
            )
        if schema_name is not None:
            if schema_name in active.blocked_schemas:
                raise GuardrailRejection(
                    GuardrailRejectionCode.FORBIDDEN_RELATION,
                    f"catalog/system schema access is forbidden: {schema_name}.{name}",
                )
            if schema_name not in active.allowed_schemas:
                raise GuardrailRejection(
                    GuardrailRejectionCode.FORBIDDEN_RELATION,
                    f"relation outside allowed schemas: {schema_name}.{name}",
                )
            if name not in allowed_views:
                raise GuardrailRejection(
                    GuardrailRejectionCode.FORBIDDEN_RELATION,
                    f"relation is not a curated analytics view: {schema_name}.{name}",
                )
        else:
            if name not in allowed_views:
                raise GuardrailRejection(
                    GuardrailRejectionCode.FORBIDDEN_RELATION,
                    f"relation is not a curated analytics view: {name}",
                )
        relations.append((schema_name, name))

    blocked_pii_relations = {item.lower() for item in active.blocked_pii_relations}
    if blocked_pii_relations:
        for view in schema.views:
            if view.name.lower() in blocked_pii_relations:
                raise GuardrailRejection(
                    GuardrailRejectionCode.FORBIDDEN_RELATION,
                    f"relation contains PII and is blocked: {view.name}",
                )
    return PolicyFindings(
        checks=(
            GuardrailCheck(
                "relation_policy",
                CheckStatus.PASS,
                f"{len(relations)} reference(s) within analytics",
            ),
        ),
        relations=tuple(relations),
    )


def check_pii_columns(
    tree: exp.Expression,
    schema: SchemaSnapshot,
    policy: GuardrailPolicy | None = None,
) -> GuardrailCheck:
    """Reject references to PII column names, including wildcard exposure."""

    active = policy or GuardrailPolicy()
    pii = {name.lower() for name in active.pii_columns}
    for node in tree.walk():
        if isinstance(node, exp.Column):
            lowered = node.name.lower()
            if lowered in pii:
                raise GuardrailRejection(
                    GuardrailRejectionCode.PII_COLUMN,
                    f"PII column is blocked: {node.name}",
                )
    snapshot_pii_columns: dict[str, set[str]] = {}
    for view in schema.views:
        cols = {column.name.lower() for column in view.columns if column.name.lower() in pii}
        if cols:
            snapshot_pii_columns[view.name] = cols
    if snapshot_pii_columns:
        for select in (node for node in tree.walk() if isinstance(node, exp.Select)):
            relation_map = _select_relation_aliases(select)
            for expression in select.expressions:
                if isinstance(expression, exp.Star):
                    exposed = list(relation_map.values())
                elif isinstance(expression, exp.Column) and isinstance(expression.this, exp.Star):
                    table = expression.table
                    if not table:
                        continue
                    exposed = [relation_map.get(table, table)]
                else:
                    continue
                for name in exposed:
                    if name in snapshot_pii_columns:
                        raise GuardrailRejection(
                            GuardrailRejectionCode.PII_COLUMN,
                            f"wildcard exposure of PII columns is blocked: {name}",
                        )
    return GuardrailCheck("pii_columns", CheckStatus.PASS, "none referenced")


def iter_relations(
    node: exp.Expression,
    visible_ctes: frozenset[str] = frozenset(),
) -> Iterator[exp.Table]:
    """Yield real table references, respecting CTE scoping."""

    if isinstance(node, exp.Table):
        if not node.db and node.name in visible_ctes:
            return
        yield node
        return

    if isinstance(node, exp.CTE):
        yield from iter_relations(node.this, visible_ctes)
        return

    with_clause = node.args.get("with_") if isinstance(node, exp.Expression) else None
    scope_ctes = visible_ctes
    if isinstance(with_clause, exp.With):
        names = set(visible_ctes)
        for cte in with_clause.expressions:
            if isinstance(cte, exp.CTE):
                names.add(cte.alias_or_name)
        scope_ctes = frozenset(names)
        for cte in with_clause.expressions:
            if isinstance(cte, exp.CTE):
                yield from iter_relations(cte.this, scope_ctes)

    for child in node.iter_expressions():
        if child is with_clause:
            continue
        yield from iter_relations(child, scope_ctes)


def _select_relation_aliases(select: exp.Select) -> dict[str, str]:
    """Map every visible alias/name to the underlying relation name."""

    mapping: dict[str, str] = {}
    nodes: list[exp.Expression] = []
    from_clause = select.args.get("from_")
    if isinstance(from_clause, exp.From) and from_clause.this is not None:
        nodes.append(from_clause.this)
    for join in select.args.get("joins") or []:
        if isinstance(join, exp.Join) and join.this is not None:
            nodes.append(join.this)
    for node in nodes:
        if isinstance(node, exp.Table):
            mapping[node.alias_or_name] = node.name
            mapping.setdefault(node.name, node.name)
    return mapping


def policy_with_defaults(**overrides: object) -> GuardrailPolicy:
    """Small test helper for creating a policy without brittle positional args."""

    return replace(GuardrailPolicy(), **overrides)  # type: ignore[arg-type]
