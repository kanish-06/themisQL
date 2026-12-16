"""Unit tests for the M5 semantic catalog linter."""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest
from themis_core.schema import SchemaColumn, SchemaSnapshot, SchemaView
from themis_core.semantic.linter import (
    LintSeverity,
    lint_semantic,
    main,
)
from themis_core.semantic.loader import load_tables

SEMANTIC_DIR = Path("semantic")
EVAL_CASES_DIR = Path("eval") / "cases"


def _copy_catalogs(tmp_path: Path) -> Path:
    target = tmp_path / "semantic"
    target.mkdir()
    for name in ("glossary.yaml", "tables.yaml", "examples.yaml"):
        shutil.copy2(SEMANTIC_DIR / name, target / name)
    return target


def _replace_in(path: Path, old: str, new: str) -> None:
    text = path.read_text(encoding="utf-8")
    assert old in text
    path.write_text(text.replace(old, new, 1), encoding="utf-8")


def _snapshot_from_tables() -> SchemaSnapshot:
    tables = load_tables(SEMANTIC_DIR / "tables.yaml")
    views = tuple(
        SchemaView(
            name=table.name,
            comment=None,
            columns=tuple(
                SchemaColumn(
                    name=column,
                    data_type="text",
                    not_null=False,
                    comment=None,
                )
                for column in table.columns
            ),
        )
        for table in tables.tables
    )
    return SchemaSnapshot(views=views)


def test_lint_semantic_passes_on_repository_catalogs() -> None:
    report = lint_semantic()

    assert report.ok
    assert report.passed
    assert report.is_valid
    assert report.errors == ()
    assert report.catalogs_checked == 3
    assert report.examples_checked == 10
    assert report.eval_cases_checked >= 12


def test_lint_semantic_cli_returns_zero_for_valid_catalogs(
    capsys: pytest.CaptureFixture[str],
) -> None:
    exit_code = main(
        [
            "--semantic-dir",
            str(SEMANTIC_DIR),
            "--eval-cases-dir",
            str(EVAL_CASES_DIR),
        ]
    )

    captured = capsys.readouterr()
    assert exit_code == 0
    assert "semantic lint passed" in captured.out


def test_lint_semantic_accepts_matching_schema_snapshot() -> None:
    report = lint_semantic(snapshot=_snapshot_from_tables())

    assert report.ok, [str(issue) for issue in report.issues]


def test_lint_semantic_rejects_invalid_sqlglot_fragment(tmp_path: Path) -> None:
    semantic_dir = _copy_catalogs(tmp_path)
    _replace_in(
        semantic_dir / "glossary.yaml",
        "expression: SUM(oi.gross_amount_cents) / 100.0",
        "expression: SUM(oi.gross_amount_cents / 100.0",
    )

    report = lint_semantic(semantic_dir, eval_cases_dir=EVAL_CASES_DIR)

    assert not report.ok
    assert any(
        issue.code == "sql_parse_error" and "metrics[revenue].expression" in issue.location
        for issue in report.errors
    )


def test_lint_semantic_rejects_invalid_example_sql(tmp_path: Path) -> None:
    semantic_dir = _copy_catalogs(tmp_path)
    _replace_in(
        semantic_dir / "examples.yaml",
        "ORDER BY c.country_code;",
        "ORDER BY ;",
    )

    report = lint_semantic(semantic_dir, eval_cases_dir=EVAL_CASES_DIR)

    assert not report.ok
    assert any(issue.code == "sql_parse_error" for issue in report.errors)


def test_lint_semantic_rejects_nonexistent_view(tmp_path: Path) -> None:
    semantic_dir = _copy_catalogs(tmp_path)
    _replace_in(
        semantic_dir / "examples.yaml",
        "FROM analytics.shipments AS sh",
        "FROM analytics.missing_shipments AS sh",
    )

    report = lint_semantic(semantic_dir, eval_cases_dir=EVAL_CASES_DIR)

    assert not report.ok
    assert any(
        issue.code == "unknown_table" and "missing_shipments" in issue.message
        for issue in report.errors
    )


def test_lint_semantic_rejects_nonexistent_column(tmp_path: Path) -> None:
    semantic_dir = _copy_catalogs(tmp_path)
    _replace_in(
        semantic_dir / "glossary.yaml",
        "SUM(oi.gross_amount_cents)",
        "SUM(oi.missing_cents)",
    )

    report = lint_semantic(semantic_dir, eval_cases_dir=EVAL_CASES_DIR)

    assert not report.ok
    assert any(
        issue.code == "unknown_column" and "missing_cents" in issue.message
        for issue in report.errors
    )


def test_lint_semantic_rejects_snapshot_column_mismatch(tmp_path: Path) -> None:
    semantic_dir = _copy_catalogs(tmp_path)
    snapshot = _snapshot_from_tables()
    first_view = snapshot.views[0]
    trimmed_views = (
        SchemaView(
            name=first_view.name,
            comment=first_view.comment,
            columns=tuple(column for column in first_view.columns if column.name != "category_id"),
        ),
        *snapshot.views[1:],
    )

    report = lint_semantic(
        semantic_dir,
        snapshot=SchemaSnapshot(views=trimmed_views),
        eval_cases_dir=EVAL_CASES_DIR,
    )

    assert not report.ok
    assert any(
        issue.code == "unknown_column" and "category_id" in issue.message for issue in report.errors
    )


def test_lint_semantic_rejects_question_overlap_with_eval_cases(tmp_path: Path) -> None:
    semantic_dir = _copy_catalogs(tmp_path)
    eval_dir = tmp_path / "cases"
    eval_dir.mkdir()
    (eval_dir / "leak.yaml").write_text(
        """
cases:
  - id: leaked_question
    question: What was revenue by country last quarter?
    gold_sql:
      - SELECT count(*) FROM analytics.products;
""".strip(),
        encoding="utf-8",
    )

    report = lint_semantic(semantic_dir, eval_cases_dir=eval_dir)

    assert not report.ok
    assert any(
        issue.code == "question_overlap" and "leaked_question" in issue.message
        for issue in report.errors
    )


def test_lint_semantic_rejects_normalized_sql_overlap_with_eval_cases(tmp_path: Path) -> None:
    semantic_dir = _copy_catalogs(tmp_path)
    eval_dir = tmp_path / "cases"
    eval_dir.mkdir()
    (eval_dir / "leak.yaml").write_text(
        """
cases:
  - id: leaked_sql
    question: A completely unrelated question
    gold_sql:
      - |
        select count(*) as delivered_order_count
        from analytics.orders
        where stat_cd in ('C', 'S')
          and not is_test
          and order_date_local >= DATE '2024-11-01'
          and order_date_local < DATE '2024-12-01';
""".strip(),
        encoding="utf-8",
    )

    report = lint_semantic(semantic_dir, eval_cases_dir=eval_dir)

    assert not report.ok
    assert any(
        issue.code == "sql_overlap" and "leaked_sql" in issue.message for issue in report.errors
    )


def test_lint_semantic_reports_loader_validation_errors(tmp_path: Path) -> None:
    semantic_dir = _copy_catalogs(tmp_path)
    _replace_in(semantic_dir / "tables.yaml", "version: 1", "version: 1\nextra_field: nope")

    report = lint_semantic(semantic_dir, eval_cases_dir=EVAL_CASES_DIR)

    assert not report.ok
    assert any(issue.code == "catalog_invalid" for issue in report.errors)
    assert all(issue.severity is LintSeverity.ERROR for issue in report.errors)
