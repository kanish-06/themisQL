"""Tests for the case schema, YAML loader and draft case file."""

from pathlib import Path

import pytest
from pydantic import ValidationError
from themis_eval.loader import load_cases
from themis_eval.models import (
    Difficulty,
    EvalCase,
    ExpectedBehavior,
    Split,
    ValidationStatus,
)

REPO_ROOT = Path(__file__).resolve().parents[2]
DRAFT_CASES = REPO_ROOT / "eval" / "cases" / "m1_draft.yaml"


def test_validation_status_defaults_to_unvalidated() -> None:
    case = EvalCase.model_validate(
        {
            "id": "case-1",
            "split": "dev",
            "question": "How many products?",
            "gold_sql": ["SELECT count(*) FROM analytics.products"],
            "difficulty": "easy",
        }
    )

    assert case.validation_status is ValidationStatus.UNVALIDATED
    assert case.expected_behavior is ExpectedBehavior.ANSWER
    assert case.tags == []
    assert case.order_sensitive is False
    assert case.numeric_tolerance is None
    assert case.notes == ""


def test_loader_accepts_cases_mapping_and_list(tmp_path: Path) -> None:
    mapping_file = tmp_path / "mapping.yaml"
    mapping_file.write_text(
        """
cases:
  - id: c1
    split: dev
    question: Q1
    gold_sql: ["SELECT 1"]
    difficulty: easy
""",
        encoding="utf-8",
    )
    list_file = tmp_path / "list.yaml"
    list_file.write_text(
        """
- id: c2
  split: test
  question: Q2
  gold_sql: ["SELECT 2"]
  difficulty: hard
  validation_status: validated
""",
        encoding="utf-8",
    )

    mapping_cases = load_cases(mapping_file)
    list_cases = load_cases(list_file)

    assert [case.id for case in mapping_cases] == ["c1"]
    assert mapping_cases[0].validation_status is ValidationStatus.UNVALIDATED
    assert [case.id for case in list_cases] == ["c2"]
    assert list_cases[0].validation_status is ValidationStatus.VALIDATED


def test_loader_rejects_duplicate_ids(tmp_path: Path) -> None:
    path = tmp_path / "dupes.yaml"
    path.write_text(
        """
cases:
  - id: dup
    split: dev
    question: Q1
    gold_sql: ["SELECT 1"]
    difficulty: easy
  - id: dup
    split: test
    question: Q2
    gold_sql: ["SELECT 2"]
    difficulty: medium
""",
        encoding="utf-8",
    )

    with pytest.raises(ValueError, match="duplicate case id"):
        load_cases(path)


def test_loader_rejects_bad_structure_and_fields(tmp_path: Path) -> None:
    bad_top = tmp_path / "bad_top.yaml"
    bad_top.write_text("not: [a, list]\nother: 1\n", encoding="utf-8")
    with pytest.raises(ValueError, match="expected a list or a mapping"):
        load_cases(bad_top)

    bad_case = tmp_path / "bad_case.yaml"
    bad_case.write_text(
        """
cases:
  - id: bad
    split: dev
    question: Q
    gold_sql: ["SELECT 1"]
    difficulty: easy
    numeric_tolerance: -0.1
""",
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="invalid case"):
        load_cases(bad_case)

    with pytest.raises(ValidationError):
        EvalCase.model_validate(
            {
                "id": "x",
                "split": "dev",
                "question": "Q",
                "gold_sql": ["SELECT 1"],
                "difficulty": "easy",
                "unknown_field": True,
            }
        )


def test_draft_cases_cover_the_required_m1_mix() -> None:
    cases = load_cases(DRAFT_CASES)

    assert len(cases) == 12
    assert len({case.id for case in cases}) == 12
    assert all(case.split is Split.DEV for case in cases)
    assert all(case.expected_behavior is ExpectedBehavior.ANSWER for case in cases)
    assert all(case.validation_status is ValidationStatus.UNVALIDATED for case in cases)
    assert all(case.notes.strip() for case in cases)

    assert sum(1 for case in cases if "single_table" in case.tags) == 3
    assert sum(1 for case in cases if "multi_join" in case.tags) == 5
    assert sum(1 for case in cases if "trap_dependent" in case.tags) == 4

    trap_tags = {tag for case in cases if "trap_dependent" in case.tags for tag in case.tags}
    assert {"money_cents", "stat_cd", "is_test", "refund_fanout", "utc_local_date"} <= (trap_tags)

    assert sum(1 for case in cases if case.order_sensitive) == 1
    ordered_case = next(case for case in cases if case.order_sensitive)
    assert "LIMIT 5" in ordered_case.gold_sql[0]

    top_n_cases = [case for case in cases if "top_n" in case.tags]
    assert len(top_n_cases) == 3
    for case in top_n_cases:
        sql = case.gold_sql[0]
        assert "ORDER BY" in sql
        assert "LIMIT 5" in sql
        assert "product_id ASC" in sql or "plan_id ASC" in sql

    assert all(case.difficulty in Difficulty for case in cases)
