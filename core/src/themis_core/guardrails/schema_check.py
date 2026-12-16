"""Advisory static column qualification against an introspected schema snapshot."""

from __future__ import annotations

from collections.abc import Iterator

from sqlglot import exp

from themis_core.guardrails.models import (
    CheckStatus,
    GuardrailCheck,
    GuardrailRejection,
    GuardrailRejectionCode,
)
from themis_core.schema import SchemaSnapshot

Columns = set[str]
SourceMap = dict[str, Columns | None]


def check_schema_qualification(
    tree: exp.Expression,
    schema: SchemaSnapshot,
) -> GuardrailCheck:
    """Validate resolvable column references and report advisory gaps.

    Known tables are checked against the snapshot's columns. Constructs that
    cannot be statically resolved (for example wildcard subqueries or computed
    output columns without aliases) become an advisory instead of a hard error.
    """

    views: dict[str, Columns] = {
        view.name: {column.name.lower() for column in view.columns} for view in schema.views
    }
    cte_columns = _resolve_cte_columns(tree, views)
    scopes: dict[int, SourceMap] = {}
    for select in (node for node in tree.walk() if isinstance(node, exp.Select)):
        scopes[id(select)] = _scope_sources(select, views, cte_columns)

    advisory = False
    for select in (node for node in tree.walk() if isinstance(node, exp.Select)):
        local = scopes[id(select)]
        ancestor_maps = _ancestor_scopes(select, scopes)
        output_aliases = _output_aliases(select)
        for column in _direct_columns(select):
            resolved = _validate_column(
                column,
                local=local,
                ancestors=ancestor_maps,
                output_aliases=output_aliases,
            )
            if resolved == "advisory":
                advisory = True

    if advisory:
        return GuardrailCheck(
            "schema_qualification",
            CheckStatus.ADVISORY,
            "some identifiers could not be statically resolved",
        )
    return GuardrailCheck(
        "schema_qualification",
        CheckStatus.PASS,
        "all resolved columns exist in the schema snapshot",
    )


def _resolve_cte_columns(
    tree: exp.Expression,
    views: dict[str, Columns],
) -> dict[str, Columns | None]:
    ctes: list[exp.CTE] = [node for node in tree.walk() if isinstance(node, exp.CTE)]
    result: dict[str, Columns | None] = {}
    for _ in range(max(1, len(ctes) + 1)):
        changed = False
        for cte in ctes:
            name = cte.alias_or_name
            alias = cte.args.get("alias")
            explicit = getattr(alias, "columns", None)
            if explicit:
                cols: Columns | None = {str(col.name).lower() for col in explicit}
            else:
                cols = _output_columns(cte.this, views, result)
            if result.get(name) != cols:
                result[name] = cols
                changed = True
        if not changed:
            break
    return result


def _output_columns(
    expression: exp.Expression,
    views: dict[str, Columns],
    cte_columns: dict[str, Columns | None],
) -> Columns | None:
    inner = expression.this if isinstance(expression, exp.Subquery) else expression
    if not isinstance(inner, exp.Select):
        return None
    names: Columns = set()
    for projection in inner.expressions:
        if isinstance(projection, exp.Star):
            return None
        if isinstance(projection, exp.Alias):
            names.add(projection.alias.lower())
            continue
        if isinstance(projection, exp.Column):
            names.add(projection.name.lower())
            continue
        return None
    return names


def _scope_sources(
    select: exp.Select,
    views: dict[str, Columns],
    cte_columns: dict[str, Columns | None],
) -> SourceMap:
    sources: SourceMap = {}
    from_clause = select.args.get("from_")
    nodes: list[exp.Expression] = []
    if isinstance(from_clause, exp.From) and from_clause.this is not None:
        nodes.append(from_clause.this)
    for join in select.args.get("joins") or []:
        if isinstance(join, exp.Join) and join.this is not None:
            nodes.append(join.this)

    for node in nodes:
        if isinstance(node, exp.Table):
            alias = node.alias_or_name
            if not node.db and node.name in cte_columns:
                sources[alias] = cte_columns[node.name]
            elif node.name in views:
                sources[alias] = views[node.name]
            else:
                sources[alias] = None
            if alias != node.name:
                sources.setdefault(node.name, sources[alias])
        elif isinstance(node, exp.Subquery):
            alias = node.alias_or_name
            sources[alias] = _output_columns(node, views, cte_columns)
        elif isinstance(node, exp.Lateral):
            alias = node.alias_or_name
            sources[alias] = _output_columns(node.this, views, cte_columns)
    return sources


def _ancestor_scopes(
    select: exp.Select,
    scopes: dict[int, SourceMap],
) -> list[SourceMap]:
    result: list[SourceMap] = []
    current = select.parent
    while current is not None:
        if isinstance(current, exp.Select) and id(current) in scopes:
            result.append(scopes[id(current)])
        current = current.parent
    return result


def _output_aliases(select: exp.Select) -> Columns:
    aliases: Columns = set()
    for projection in select.expressions:
        if isinstance(projection, exp.Alias):
            aliases.add(projection.alias.lower())
    return aliases


def _direct_columns(select: exp.Select) -> Iterator[exp.Column]:
    def walk(node: exp.Expression) -> Iterator[exp.Column]:
        for child in node.iter_expressions():
            if isinstance(child, exp.Select):
                continue
            if isinstance(child, exp.Column):
                yield child
                continue
            yield from walk(child)

    yield from walk(select)


def _validate_column(
    column: exp.Column,
    *,
    local: SourceMap,
    ancestors: list[SourceMap],
    output_aliases: Columns,
) -> str:
    name = column.name.lower()
    table = column.table.lower() if column.table else ""

    if isinstance(column.this, exp.Star):
        if not table:
            return "ok"
        for scope in (local, *ancestors):
            if table in scope:
                return "ok" if scope[table] is not None else "advisory"
        if any(columns is None for scope in (local, *ancestors) for columns in scope.values()):
            return "advisory"
        _reject_unknown(column)

    if table:
        for scope in (local, *ancestors):
            if table in scope:
                columns = scope[table]
                if columns is None:
                    return "advisory"
                if name in columns:
                    return "ok"
                _reject_unknown(column)
        if any(columns is None for scope in (local, *ancestors) for columns in scope.values()):
            return "advisory"
        _reject_unknown(column)

    known_sets = [columns for columns in local.values() if columns is not None]
    if any(name in columns for columns in known_sets):
        return "ok"
    if name in output_aliases:
        return "ok"
    for scope in ancestors:
        for columns in scope.values():
            if columns is None:
                return "advisory"
            if name in columns:
                return "ok"
    if any(columns is None for columns in local.values()):
        return "advisory"
    if not local and output_aliases:
        return "ok"
    _reject_unknown(column)
    return "advisory"


def _reject_unknown(column: exp.Column) -> None:
    qualified = column.sql(dialect="postgres")
    raise GuardrailRejection(
        GuardrailRejectionCode.UNKNOWN_IDENTIFIER,
        f"unknown column identifier for analytics snapshot: {qualified}",
    )
