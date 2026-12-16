"""Offline CI linter for the semantic metric catalogs (M5).

Checks that:

- ``glossary.yaml``, ``tables.yaml`` and ``examples.yaml`` conform to their
  Pydantic schemas;
- every metric expression, filter, join, dimension and few-shot SQL example
  parses cleanly with ``sqlglot`` (PostgreSQL dialect);
- every referenced view and column exists in ``tables.yaml`` and, when a
  ``SchemaSnapshot`` or ``--db-url`` is supplied, in the live ``analytics``
  schema;
- no question or normalized SQL overlaps between ``semantic/examples.yaml``
  and ``eval/cases/*.yaml`` (benchmark-leakage protection).

The module is runnable as ``python -m themis_core.semantic.linter``.
"""

from __future__ import annotations

import argparse
import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import Any

import sqlglot
import yaml
from sqlglot import Expr, exp
from sqlglot.errors import ParseError
from sqlglot.optimizer.scope import Scope, traverse_scope

from themis_core.schema import SchemaSnapshot, introspect_analytics
from themis_core.semantic.loader import (
    SemanticLoadError,
    load_examples,
    load_glossary,
    load_tables,
)
from themis_core.semantic.models import ExamplesBank, Glossary, Metric, TablesCatalog

_REPO_ROOT = Path(__file__).resolve().parents[4]


class LintSeverity(StrEnum):
    """Severity of a semantic lint issue."""

    ERROR = "error"
    WARNING = "warning"


@dataclass(frozen=True, slots=True)
class LintIssue:
    """One semantic lint finding."""

    code: str
    message: str
    location: str = ""
    severity: LintSeverity = LintSeverity.ERROR

    def __str__(self) -> str:
        prefix = f"{self.severity.value}: [{self.code}]"
        if self.location:
            return f"{prefix} {self.location}: {self.message}"
        return f"{prefix} {self.message}"


@dataclass(frozen=True, slots=True)
class LintReport:
    """Result of linting the semantic catalogs."""

    issues: tuple[LintIssue, ...] = ()
    catalogs_checked: int = 0
    examples_checked: int = 0
    eval_cases_checked: int = 0

    @property
    def errors(self) -> tuple[LintIssue, ...]:
        return tuple(i for i in self.issues if i.severity is LintSeverity.ERROR)

    @property
    def warnings(self) -> tuple[LintIssue, ...]:
        return tuple(i for i in self.issues if i.severity is LintSeverity.WARNING)

    @property
    def ok(self) -> bool:
        return not self.errors

    @property
    def passed(self) -> bool:
        return self.ok

    @property
    def is_valid(self) -> bool:
        return self.ok

    @property
    def valid(self) -> bool:
        return self.ok

    def raise_for_errors(self) -> None:
        if not self.ok:
            details = "\n".join(str(issue) for issue in self.errors)
            raise SemanticLintError(f"Semantic catalog lint failed:\n{details}")


class SemanticLintError(RuntimeError):
    """Raised when a lint report contains errors and the caller requests failure."""


@dataclass(frozen=True, slots=True)
class _EvalReference:
    case_id: str
    source: str
    question_norm: str
    sql_norms: tuple[str, ...]


def _default_semantic_dir() -> Path:
    local = Path("semantic")
    return local if local.exists() else _REPO_ROOT / "semantic"


def _default_eval_cases_dir() -> Path:
    local = Path("eval") / "cases"
    return local if local.exists() else _REPO_ROOT / "eval" / "cases"


def _normal_question(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", text.lower()).strip()


def _normal_sql(sql: str) -> str:
    try:
        parsed = sqlglot.parse_one(
            sql,
            dialect="postgres",
            error_level=sqlglot.ErrorLevel.RAISE,
        )
    except ParseError:
        return " ".join(sql.lower().split()).rstrip(";")
    return parsed.sql(dialect="postgres", pretty=False).lower()


def _parse_fragment(
    text: str,
    *,
    location: str,
    issues: list[LintIssue],
) -> Expr | None:
    if not text.strip():
        issues.append(LintIssue("sql_parse_error", "SQL fragment is empty", location))
        return None
    try:
        parsed = sqlglot.parse_one(
            text,
            dialect="postgres",
            error_level=sqlglot.ErrorLevel.RAISE,
        )
    except ParseError as exc:
        issues.append(LintIssue("sql_parse_error", f"Invalid SQL fragment: {exc}", location))
        return None
    if isinstance(parsed, exp.Command):
        issues.append(
            LintIssue("sql_parse_error", "SQL fragment parsed as an unsupported command", location)
        )
        return None
    return parsed


def _parse_statement(
    sql: str,
    *,
    location: str,
    issues: list[LintIssue],
) -> Expr | None:
    if not sql.strip():
        issues.append(LintIssue("sql_parse_error", "SQL statement is empty", location))
        return None
    try:
        statements = sqlglot.parse(
            sql,
            dialect="postgres",
            error_level=sqlglot.ErrorLevel.RAISE,
        )
    except ParseError as exc:
        issues.append(LintIssue("sql_parse_error", f"Invalid SQL statement: {exc}", location))
        return None
    parsed = [statement for statement in statements if statement is not None]
    if len(parsed) != 1:
        issues.append(
            LintIssue(
                "sql_parse_error",
                f"Expected exactly one SQL statement, found {len(parsed)}",
                location,
            )
        )
        return None
    if isinstance(parsed[0], exp.Command):
        issues.append(LintIssue("sql_parse_error", "SQL statement parsed as a command", location))
        return None
    return parsed[0]


def _catalog_columns(tables: TablesCatalog) -> dict[str, set[str]]:
    columns: dict[str, set[str]] = {}
    for table in tables.tables:
        cols = {name.lower() for name in table.columns}
        cols.update(name.lower() for name in table.join_keys)
        columns[table.name.lower()] = cols
    return columns


def _snapshot_columns(snapshot: SchemaSnapshot) -> dict[str, set[str]]:
    return {
        view.name.lower(): {column.name.lower() for column in view.columns}
        for view in snapshot.views
    }


def _issue_table(
    table_name: str,
    *,
    location: str,
    catalog_tables: dict[str, set[str]] | None,
    snapshot_tables: dict[str, set[str]] | None,
    issues: list[LintIssue],
) -> None:
    if catalog_tables is not None and table_name not in catalog_tables:
        issues.append(
            LintIssue(
                "unknown_table",
                f"View '{table_name}' does not exist in semantic/tables.yaml",
                location,
            )
        )
    if snapshot_tables is not None and table_name not in snapshot_tables:
        issues.append(
            LintIssue(
                "unknown_table",
                f"View '{table_name}' does not exist in the live analytics schema",
                location,
            )
        )


def _issue_column(
    table_name: str,
    column_name: str,
    *,
    location: str,
    catalog_tables: dict[str, set[str]] | None,
    snapshot_tables: dict[str, set[str]] | None,
    issues: list[LintIssue],
) -> bool:
    """Validate a column and return whether it was found in the catalog."""

    found = True
    if catalog_tables is not None:
        if table_name not in catalog_tables:
            found = False
        elif column_name not in catalog_tables[table_name]:
            found = False
            issues.append(
                LintIssue(
                    "unknown_column",
                    f"Column '{table_name}.{column_name}' does not exist in semantic/tables.yaml",
                    location,
                )
            )
    if (
        snapshot_tables is not None
        and table_name in snapshot_tables
        and column_name not in snapshot_tables[table_name]
    ):
        issues.append(
            LintIssue(
                "unknown_column",
                f"Column '{table_name}.{column_name}' does not exist in the live analytics schema",
                location,
            )
        )
    return found


def _check_fragment_references(
    expression: Expr,
    *,
    location: str,
    metric_tables: tuple[str, ...] | None,
    catalog_tables: dict[str, set[str]] | None,
    snapshot_tables: dict[str, set[str]] | None,
    issues: list[LintIssue],
) -> None:
    table_scope = (
        tuple(table.lower() for table in metric_tables)
        if metric_tables is not None
        else tuple(catalog_tables.keys())
        if catalog_tables is not None
        else ()
    )

    for column in expression.find_all(exp.Column):
        qualifier = column.table.lower()
        name = column.name.lower()
        if not name or name == "*":
            continue
        if qualifier:
            if catalog_tables is not None and qualifier in catalog_tables:
                _issue_column(
                    qualifier,
                    name,
                    location=location,
                    catalog_tables=catalog_tables,
                    snapshot_tables=snapshot_tables,
                    issues=issues,
                )
                continue
            if snapshot_tables is not None and qualifier in snapshot_tables:
                _issue_column(
                    qualifier,
                    name,
                    location=location,
                    catalog_tables=catalog_tables,
                    snapshot_tables=snapshot_tables,
                    issues=issues,
                )
                continue

            # Fragment aliases (oi, rf, o) are local to a metric definition.
            candidate_tables = table_scope
            if not candidate_tables:
                continue
            matches = [
                table
                for table in candidate_tables
                if catalog_tables is None
                or table not in catalog_tables
                or name in catalog_tables[table]
            ]
            if catalog_tables is not None and not matches:
                issues.append(
                    LintIssue(
                        "unknown_column",
                        f"Column '{qualifier}.{name}' is not present in metric tables "
                        f"{list(candidate_tables)}",
                        location,
                    )
                )
            if snapshot_tables is not None and matches:
                snapshot_matches = [
                    table
                    for table in candidate_tables
                    if table in snapshot_tables and name in snapshot_tables[table]
                ]
                if not snapshot_matches:
                    issues.append(
                        LintIssue(
                            "unknown_column",
                            f"Column '{qualifier}.{name}' is not present in metric tables "
                            "in the live analytics schema",
                            location,
                        )
                    )
            continue

        # Unqualified column in a fragment: it must exist in at least one scoped table.
        if not table_scope:
            continue
        if catalog_tables is not None and not any(
            name in catalog_tables.get(table, set()) for table in table_scope
        ):
            issues.append(
                LintIssue(
                    "unknown_column",
                    f"Column '{name}' does not exist in any scoped table in tables.yaml",
                    location,
                )
            )
        if (
            snapshot_tables is not None
            and table_scope
            and not any(name in snapshot_tables.get(table, set()) for table in table_scope)
        ):
            issues.append(
                LintIssue(
                    "unknown_column",
                    f"Column '{name}' does not exist in any scoped table in the live schema",
                    location,
                )
            )


def _scope_output_columns(scope: Scope) -> set[str] | None:
    expression = scope.expression
    if not isinstance(expression, exp.Select):
        return None
    columns: set[str] = set()
    for projection in expression.expressions:
        if isinstance(projection, exp.Star):
            return None
        alias = projection.alias_or_name
        if not alias or alias == "*":
            return None
        columns.add(alias.lower())
    return columns


def _select_aliases(expression: Expr) -> set[str]:
    if not isinstance(expression, exp.Select):
        return set()
    aliases: set[str] = set()
    for projection in expression.expressions:
        alias = projection.alias_or_name
        if alias and alias != "*":
            aliases.add(alias.lower())
    return aliases


def _check_statement_references(
    expression: Expr,
    *,
    location: str,
    catalog_tables: dict[str, set[str]] | None,
    snapshot_tables: dict[str, set[str]] | None,
    issues: list[LintIssue],
) -> None:
    reported_tables: set[tuple[str, str]] = set()

    for scope in traverse_scope(expression):
        sources = scope.sources
        for source in sources.values():
            if isinstance(source, exp.Table) and source.name:
                table_name = source.name.lower()
                key = (location, table_name)
                if key not in reported_tables:
                    reported_tables.add(key)
                    _issue_table(
                        table_name,
                        location=location,
                        catalog_tables=catalog_tables,
                        snapshot_tables=snapshot_tables,
                        issues=issues,
                    )

        select_aliases = _select_aliases(scope.expression)
        for column in scope.columns:
            qualifier = column.table.lower()
            name = column.name.lower()
            if not name or name == "*":
                continue
            if qualifier:
                if qualifier in sources:
                    source = sources[qualifier]
                    if isinstance(source, exp.Table):
                        real_table = source.name.lower()
                        if real_table:
                            _issue_column(
                                real_table,
                                name,
                                location=location,
                                catalog_tables=catalog_tables,
                                snapshot_tables=snapshot_tables,
                                issues=issues,
                            )
                    else:
                        allowed = _scope_output_columns(source)
                        if allowed is not None and name not in allowed:
                            issues.append(
                                LintIssue(
                                    "unknown_column",
                                    f"Column '{qualifier}.{name}' is not exposed by CTE/subquery",
                                    location,
                                )
                            )
                elif qualifier in (catalog_tables or {}) or qualifier in (snapshot_tables or {}):
                    _issue_column(
                        qualifier,
                        name,
                        location=location,
                        catalog_tables=catalog_tables,
                        snapshot_tables=snapshot_tables,
                        issues=issues,
                    )
                else:
                    issues.append(
                        LintIssue(
                            "unknown_table",
                            f"Unknown table or alias '{qualifier}' for column '{name}'",
                            location,
                        )
                    )
                continue

            if name in select_aliases:
                continue

            known_sources = True
            possible: set[str] = set()
            for source in sources.values():
                if isinstance(source, exp.Table):
                    table_name = source.name.lower()
                    if catalog_tables is not None and table_name in catalog_tables:
                        possible.update(catalog_tables[table_name])
                    elif snapshot_tables is not None and table_name in snapshot_tables:
                        possible.update(snapshot_tables[table_name])
                    else:
                        known_sources = False
                else:
                    output = _scope_output_columns(source)
                    if output is None:
                        known_sources = False
                    else:
                        possible.update(output)
            if known_sources and sources and name not in possible:
                issues.append(
                    LintIssue(
                        "unknown_column",
                        f"Column '{name}' does not exist in any source relation",
                        location,
                    )
                )


def _parse_join_fragment(text: str) -> str:
    # Join annotations such as "(LEFT)" describe the join type, not SQL.
    return re.sub(r"\s*\([A-Za-z_]+\)\s*$", "", text).strip()


def _load_eval_references(eval_dir: Path) -> list[_EvalReference]:
    references: list[_EvalReference] = []
    if not eval_dir.exists():
        return references
    files = sorted([*eval_dir.glob("*.yaml"), *eval_dir.glob("*.yml")])
    for path in files:
        data: Any = yaml.safe_load(path.read_text(encoding="utf-8"))
        if data is None:
            continue
        if isinstance(data, dict):
            cases = data.get("cases", [])
        elif isinstance(data, list):
            cases = data
        else:
            continue
        if not isinstance(cases, list):
            continue
        for raw_case in cases:
            if not isinstance(raw_case, dict):
                continue
            case_id = str(raw_case.get("id", path.stem))
            question = str(raw_case.get("question", ""))
            gold = raw_case.get("gold_sql", [])
            if isinstance(gold, str):
                gold_sqls = [gold]
            elif isinstance(gold, list):
                gold_sqls = [str(item) for item in gold]
            else:
                gold_sqls = []
            references.append(
                _EvalReference(
                    case_id=case_id,
                    source=str(path),
                    question_norm=_normal_question(question),
                    sql_norms=tuple(_normal_sql(sql) for sql in gold_sqls),
                )
            )
    return references


def _check_overlap(
    examples: ExamplesBank,
    eval_references: Iterable[_EvalReference],
    *,
    issues: list[LintIssue],
) -> None:
    question_index: dict[str, list[str]] = {}
    sql_index: dict[str, list[str]] = {}
    for reference in eval_references:
        if reference.question_norm:
            question_index.setdefault(reference.question_norm, []).append(reference.case_id)
        for sql_norm in reference.sql_norms:
            sql_index.setdefault(sql_norm, []).append(reference.case_id)

    for example in examples.examples:
        location = f"examples.{example.id}"
        question_norm = _normal_question(example.question)
        if question_norm in question_index:
            conflicts = ", ".join(sorted(set(question_index[question_norm])))
            issues.append(
                LintIssue(
                    "question_overlap",
                    f"Question overlaps with eval case(s): {conflicts}",
                    location,
                )
            )
        sql_norm = _normal_sql(example.sql)
        if sql_norm in sql_index:
            conflicts = ", ".join(sorted(set(sql_index[sql_norm])))
            issues.append(
                LintIssue(
                    "sql_overlap",
                    f"Normalized SQL overlaps with eval case(s): {conflicts}",
                    location,
                )
            )


def lint_semantic(
    semantic_dir: Path | str | None = None,
    *,
    glossary_path: Path | str | None = None,
    tables_path: Path | str | None = None,
    examples_path: Path | str | None = None,
    snapshot: SchemaSnapshot | None = None,
    db_url: str | None = None,
    eval_cases_dir: Path | str | None = None,
    eval_cases_path: Path | str | None = None,
) -> LintReport:
    """Lint the semantic catalogs and return a structured report."""

    issues: list[LintIssue] = []
    base_dir = Path(semantic_dir) if semantic_dir is not None else _default_semantic_dir()
    glossary_file = Path(glossary_path) if glossary_path is not None else base_dir / "glossary.yaml"
    tables_file = Path(tables_path) if tables_path is not None else base_dir / "tables.yaml"
    examples_file = Path(examples_path) if examples_path is not None else base_dir / "examples.yaml"
    eval_dir = (
        Path(eval_cases_dir)
        if eval_cases_dir is not None
        else Path(eval_cases_path)
        if eval_cases_path is not None
        else _default_eval_cases_dir()
    )

    if snapshot is None and db_url:
        try:
            snapshot = introspect_analytics(db_url)
        except Exception as exc:
            issues.append(
                LintIssue(
                    "db_introspection_failed",
                    f"Could not introspect target database: {exc}",
                    location="--db-url",
                )
            )

    glossary: Glossary | None = None
    tables: TablesCatalog | None = None
    examples: ExamplesBank | None = None
    catalogs_checked = 0

    try:
        glossary = load_glossary(glossary_file)
        catalogs_checked += 1
    except SemanticLoadError as exc:
        issues.append(LintIssue("catalog_invalid", str(exc), str(glossary_file)))

    try:
        tables = load_tables(tables_file)
        catalogs_checked += 1
    except SemanticLoadError as exc:
        issues.append(LintIssue("catalog_invalid", str(exc), str(tables_file)))

    try:
        examples = load_examples(examples_file)
        catalogs_checked += 1
    except SemanticLoadError as exc:
        issues.append(LintIssue("catalog_invalid", str(exc), str(examples_file)))

    catalog_tables = _catalog_columns(tables) if tables is not None else None
    snapshot_tables = _snapshot_columns(snapshot) if snapshot is not None else None

    if tables is not None and snapshot_tables is not None:
        for table in tables.tables:
            table_name = table.name.lower()
            if table_name not in snapshot_tables:
                issues.append(
                    LintIssue(
                        "unknown_table",
                        f"View '{table.name}' in tables.yaml is missing from the live schema",
                        f"tables.{table.name}",
                    )
                )
                continue
            for column in table.columns:
                if column.lower() not in snapshot_tables[table_name]:
                    issues.append(
                        LintIssue(
                            "unknown_column",
                            f"Column '{table.name}.{column}' in tables.yaml is missing "
                            "from the live schema",
                            f"tables.{table.name}.columns",
                        )
                    )
            for join_key in table.join_keys:
                if join_key.lower() not in snapshot_tables[table_name]:
                    issues.append(
                        LintIssue(
                            "unknown_column",
                            f"Join key '{table.name}.{join_key}' in tables.yaml is missing "
                            "from the live schema",
                            f"tables.{table.name}.join_keys",
                        )
                    )

    if tables is not None:
        for table in tables.tables:
            for index, exclusion in enumerate(table.default_exclusions):
                location = f"tables.{table.name}.default_exclusions[{index}]"
                parsed = _parse_fragment(exclusion, location=location, issues=issues)
                if parsed is not None:
                    _check_fragment_references(
                        parsed,
                        location=location,
                        metric_tables=(table.name,),
                        catalog_tables=catalog_tables,
                        snapshot_tables=snapshot_tables,
                        issues=issues,
                    )

    if glossary is not None:
        global_rules = glossary.global_rules
        for index, exclusion in enumerate(global_rules.default_exclusions):
            location = f"glossary.global_rules.default_exclusions[{index}]"
            parsed = _parse_fragment(exclusion, location=location, issues=issues)
            if parsed is not None:
                _check_fragment_references(
                    parsed,
                    location=location,
                    metric_tables=None,
                    catalog_tables=catalog_tables,
                    snapshot_tables=snapshot_tables,
                    issues=issues,
                )

        for dimension in glossary.dimensions:
            location = f"glossary.dimensions[{dimension.id}].column"
            parts = dimension.column.split(".")
            if len(parts) != 2:
                issues.append(
                    LintIssue(
                        "unknown_column",
                        f"Dimension column '{dimension.column}' must be table.column",
                        location,
                    )
                )
                continue
            _issue_column(
                parts[0].lower(),
                parts[1].lower(),
                location=location,
                catalog_tables=catalog_tables,
                snapshot_tables=snapshot_tables,
                issues=issues,
            )

        for metric in glossary.metrics:
            _lint_metric(
                metric,
                catalog_tables=catalog_tables,
                snapshot_tables=snapshot_tables,
                issues=issues,
            )

    if examples is not None:
        for example in examples.examples:
            location = f"examples.{example.id}.sql"
            parsed = _parse_statement(example.sql, location=location, issues=issues)
            if parsed is not None:
                _check_statement_references(
                    parsed,
                    location=location,
                    catalog_tables=catalog_tables,
                    snapshot_tables=snapshot_tables,
                    issues=issues,
                )

        eval_references = _load_eval_references(eval_dir)
        _check_overlap(examples, eval_references, issues=issues)
    else:
        eval_references = []

    return LintReport(
        issues=tuple(issues),
        catalogs_checked=catalogs_checked,
        examples_checked=len(examples.examples) if examples is not None else 0,
        eval_cases_checked=len(eval_references),
    )


def _lint_metric(
    metric: Metric,
    *,
    catalog_tables: dict[str, set[str]] | None,
    snapshot_tables: dict[str, set[str]] | None,
    issues: list[LintIssue],
) -> None:
    metric_tables = tuple(metric.requires.tables)
    for table_name in metric_tables:
        _issue_table(
            table_name.lower(),
            location=f"glossary.metrics[{metric.id}].requires.tables",
            catalog_tables=catalog_tables,
            snapshot_tables=snapshot_tables,
            issues=issues,
        )

    expression_location = f"glossary.metrics[{metric.id}].expression"
    expression = _parse_fragment(metric.expression, location=expression_location, issues=issues)
    if expression is not None:
        _check_fragment_references(
            expression,
            location=expression_location,
            metric_tables=metric_tables,
            catalog_tables=catalog_tables,
            snapshot_tables=snapshot_tables,
            issues=issues,
        )

    for index, filter_text in enumerate(metric.canonical_filters):
        location = f"glossary.metrics[{metric.id}].canonical_filters[{index}]"
        parsed = _parse_fragment(filter_text, location=location, issues=issues)
        if parsed is not None:
            _check_fragment_references(
                parsed,
                location=location,
                metric_tables=metric_tables,
                catalog_tables=catalog_tables,
                snapshot_tables=snapshot_tables,
                issues=issues,
            )

    for index, join_text in enumerate(metric.requires.joins):
        location = f"glossary.metrics[{metric.id}].requires.joins[{index}]"
        parsed = _parse_fragment(
            _parse_join_fragment(join_text),
            location=location,
            issues=issues,
        )
        if parsed is not None:
            _check_fragment_references(
                parsed,
                location=location,
                metric_tables=metric_tables,
                catalog_tables=catalog_tables,
                snapshot_tables=snapshot_tables,
                issues=issues,
            )

    if metric.time_column:
        location = f"glossary.metrics[{metric.id}].time_column"
        parts = metric.time_column.split(".")
        if len(parts) != 2:
            issues.append(
                LintIssue(
                    "unknown_column",
                    f"time_column '{metric.time_column}' must be table.column",
                    location,
                )
            )
        else:
            _issue_column(
                parts[0].lower(),
                parts[1].lower(),
                location=location,
                catalog_tables=catalog_tables,
                snapshot_tables=snapshot_tables,
                issues=issues,
            )

    for index, metric_example in enumerate(metric.examples):
        location = f"glossary.metrics[{metric.id}].examples[{index}].sql"
        parsed = _parse_statement(metric_example.sql, location=location, issues=issues)
        if parsed is not None:
            _check_statement_references(
                parsed,
                location=location,
                catalog_tables=catalog_tables,
                snapshot_tables=snapshot_tables,
                issues=issues,
            )


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m themis_core.semantic.linter",
        description="Lint the themisQL semantic metric catalogs.",
    )
    parser.add_argument(
        "--semantic-dir",
        type=Path,
        default=None,
        help="directory containing glossary.yaml, tables.yaml, examples.yaml",
    )
    parser.add_argument("--glossary", type=Path, default=None, help="path to glossary.yaml")
    parser.add_argument("--tables", type=Path, default=None, help="path to tables.yaml")
    parser.add_argument("--examples", type=Path, default=None, help="path to examples.yaml")
    parser.add_argument(
        "--eval-cases-dir",
        type=Path,
        default=None,
        help="directory of eval YAML cases checked for example overlap",
    )
    parser.add_argument(
        "--db-url",
        default=None,
        help="optional target database DSN for live analytics schema validation",
    )
    parser.add_argument(
        "--check-db",
        action="store_true",
        help="use TARGET_DATABASE_URL when --db-url is omitted",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    """CLI entry point: print lint findings and return exit status 0 or 1."""

    args = _build_parser().parse_args(argv)
    db_url = args.db_url
    if db_url is None and args.check_db:
        import os

        db_url = os.environ.get("TARGET_DATABASE_URL")
        if not db_url:
            print("--check-db requires --db-url or TARGET_DATABASE_URL")
            return 2
    report = lint_semantic(
        args.semantic_dir,
        glossary_path=args.glossary,
        tables_path=args.tables,
        examples_path=args.examples,
        db_url=db_url,
        eval_cases_dir=args.eval_cases_dir,
    )
    for issue in report.issues:
        print(issue)
    if report.ok:
        print(
            "semantic lint passed: "
            f"{report.catalogs_checked} catalogs, "
            f"{report.examples_checked} examples, "
            f"{report.eval_cases_checked} eval cases checked"
        )
        return 0
    print(f"semantic lint failed with {len(report.errors)} error(s)")
    return 1


# Friendly aliases for callers that prefer catalog-oriented names.
lint_catalogs = lint_semantic
lint_catalog = lint_semantic


if __name__ == "__main__":  # pragma: no cover - exercised via CLI tests
    raise SystemExit(main())
