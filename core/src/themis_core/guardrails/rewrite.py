"""AST-only LIMIT injection/clamping and serialization."""

from __future__ import annotations

from dataclasses import dataclass

from sqlglot import exp

from themis_core.guardrails.models import (
    CheckStatus,
    GuardrailCheck,
    GuardrailRejection,
    GuardrailRejectionCode,
    GuardrailRewrite,
)

SUBLIMIT_ALIAS = "_themis_limit"


@dataclass(frozen=True, slots=True)
class LimitRewriteResult:
    """Rewritten tree plus report metadata."""

    tree: exp.Expression
    original_limit: int | None
    effective_limit: int
    rewrites: tuple[GuardrailRewrite, ...]
    check: GuardrailCheck


def rewrite_limit(tree: exp.Expression, max_rows: int) -> LimitRewriteResult:
    """Inject or clamp an outermost LIMIT so results cannot exceed max_rows."""

    if max_rows < 1:
        raise ValueError("max_rows must be at least 1")

    original = _extract_limit(tree)
    rewrites: list[GuardrailRewrite] = []

    if isinstance(tree, (exp.Union, exp.Intersect, exp.Except)):
        effective = max_rows if original is None else min(original, max_rows)
        tree.set("limit", None)
        if original is None:
            rewrites.append(
                GuardrailRewrite(
                    "inject_limit",
                    f"wrapped set operation with outermost LIMIT {effective}",
                )
            )
        elif original > max_rows:
            rewrites.append(
                GuardrailRewrite(
                    "clamp_limit",
                    f"clamped set operation LIMIT {original} -> {effective}",
                )
            )
        else:
            rewrites.append(
                GuardrailRewrite(
                    "wrap_set_operation",
                    f"wrapped set operation with outermost LIMIT {effective}",
                )
            )
        wrapped = (
            exp.select("*")
            .from_(
                exp.Subquery(
                    this=tree,
                    alias=exp.TableAlias(this=exp.to_identifier(SUBLIMIT_ALIAS)),
                )
            )
            .limit(effective)
        )
        return LimitRewriteResult(
            tree=wrapped,
            original_limit=original,
            effective_limit=effective,
            rewrites=tuple(rewrites),
            check=GuardrailCheck(
                "limit_rewrite",
                CheckStatus.PASS,
                f"outermost LIMIT {effective} (original={original})",
            ),
        )

    if not isinstance(tree, exp.Select):
        raise GuardrailRejection(
            GuardrailRejectionCode.FORBIDDEN_STATEMENT,
            "LIMIT rewriting only supports SELECT/set-operation roots",
        )

    if original is None:
        tree.set("limit", exp.Limit(expression=exp.Literal.number(max_rows)))
        rewrites.append(GuardrailRewrite("inject_limit", f"injected outermost LIMIT {max_rows}"))
        effective = max_rows
    elif original > max_rows:
        tree.set("limit", exp.Limit(expression=exp.Literal.number(max_rows)))
        rewrites.append(
            GuardrailRewrite("clamp_limit", f"clamped outermost LIMIT {original} -> {max_rows}")
        )
        effective = max_rows
    else:
        effective = original

    return LimitRewriteResult(
        tree=tree,
        original_limit=original,
        effective_limit=effective,
        rewrites=tuple(rewrites),
        check=GuardrailCheck(
            "limit_rewrite",
            CheckStatus.PASS,
            (
                f"outermost LIMIT {effective} (original={original})"
                if rewrites
                else f"existing outermost LIMIT {effective} retained"
            ),
        ),
    )


def serialize_from_ast(tree: exp.Expression) -> str:
    """Serialize the final SQL exclusively from the rewritten AST."""

    return tree.sql(dialect="postgres")


def _extract_limit(tree: exp.Expression) -> int | None:
    limit_node = tree.args.get("limit")
    if limit_node is None:
        return None
    if isinstance(limit_node, exp.Fetch):
        if limit_node.args.get("limit_options") is not None:
            options = limit_node.args["limit_options"]
            if getattr(options, "with_ties", False) or getattr(options, "percent", False):
                raise GuardrailRejection(
                    GuardrailRejectionCode.INVALID_LIMIT,
                    "FETCH ... WITH TIES / PERCENT cannot be safely clamped",
                )
        value_node = limit_node.args.get("count")
    elif isinstance(limit_node, exp.Limit):
        value_node = limit_node.args.get("expression") or limit_node.this
    else:
        raise GuardrailRejection(
            GuardrailRejectionCode.INVALID_LIMIT,
            f"unsupported LIMIT construct: {type(limit_node).__name__}",
        )

    if value_node is None:
        return None
    if isinstance(value_node, exp.Var) and value_node.name.upper() == "ALL":
        return None
    if isinstance(value_node, exp.Literal) and not value_node.is_string:
        try:
            value = int(str(value_node.this))
        except ValueError as exc:
            raise GuardrailRejection(
                GuardrailRejectionCode.INVALID_LIMIT,
                "LIMIT must be an integer literal",
            ) from exc
        if value < 0:
            raise GuardrailRejection(
                GuardrailRejectionCode.INVALID_LIMIT,
                "LIMIT must not be negative",
            )
        return value
    raise GuardrailRejection(
        GuardrailRejectionCode.INVALID_LIMIT,
        "LIMIT must be an integer literal or ALL",
    )
