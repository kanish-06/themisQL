"""Tests for per-case result records and the Markdown report generator."""

from pathlib import Path

from themis_eval.models import Difficulty, ExpectedBehavior, Split
from themis_eval.records import (
    CaseResult,
    Verdict,
    load_results_jsonl,
    write_results_jsonl,
)
from themis_eval.report import (
    ReportProvenance,
    generate_markdown_report,
    write_markdown_report,
)


def synthetic_results() -> list[CaseResult]:
    return [
        CaseResult(
            case_id="c1",
            split=Split.DEV,
            tags=["alpha", "beta"],
            difficulty=Difficulty.EASY,
            expected_behavior=ExpectedBehavior.ANSWER,
            verdict=Verdict.STRICT_MATCH,
            strict_correct=True,
            lenient_correct=True,
            predicted_sql="SELECT 1",
        ),
        CaseResult(
            case_id="c2",
            split=Split.DEV,
            tags=["alpha"],
            difficulty=Difficulty.MEDIUM,
            expected_behavior=ExpectedBehavior.ANSWER,
            verdict=Verdict.LENIENT_MATCH,
            strict_correct=False,
            lenient_correct=True,
            predicted_sql="SELECT 1, 2",
        ),
        CaseResult(
            case_id="c3",
            split=Split.TEST,
            tags=["beta"],
            difficulty=Difficulty.HARD,
            expected_behavior=ExpectedBehavior.ANSWER,
            verdict=Verdict.MISMATCH,
            strict_correct=False,
            lenient_correct=False,
        ),
        CaseResult(
            case_id="c4",
            split=Split.TEST,
            tags=["alpha", "beta"],
            difficulty=Difficulty.HARD,
            expected_behavior=ExpectedBehavior.CLARIFY,
            verdict=Verdict.ERROR,
            error="database timeout",
        ),
        CaseResult(
            case_id="c5",
            split=Split.DEV,
            tags=[],
            difficulty=Difficulty.EASY,
            expected_behavior=ExpectedBehavior.REFUSE,
            verdict=Verdict.STRICT_MATCH,
            strict_correct=True,
            lenient_correct=True,
        ),
    ]


def test_result_records_round_trip_as_jsonl(tmp_path: Path) -> None:
    results = synthetic_results()
    path = tmp_path / "nested" / "results.jsonl"

    write_results_jsonl(path, results)
    loaded = load_results_jsonl(path)

    assert loaded == results
    lines = path.read_text(encoding="utf-8").strip().splitlines()
    assert len(lines) == len(results)
    assert '"verdict":"strict_match"' in lines[0]


def test_result_record_rejects_extra_fields() -> None:
    result = synthetic_results()[0]
    payload = result.model_dump(mode="json")
    payload["unexpected"] = True

    try:
        CaseResult.model_validate(payload)
    except ValueError as exc:
        assert "unexpected" in str(exc)
    else:
        raise AssertionError("extra field should be rejected")


def test_markdown_report_groups_by_split_tag_difficulty_and_verdict(
    tmp_path: Path,
) -> None:
    results = synthetic_results()

    report = generate_markdown_report(results)

    assert "# themisQL Evaluation Report" in report
    assert "| 5 | 2 | 3 | 1 | 40.0% | 60.0% |" in report

    assert "## By split" in report
    assert "| dev | 3 | 2 | 3 | 0 | 66.7% |" in report
    assert "| test | 2 | 0 | 0 | 1 | 0.0% |" in report

    assert "## By tag" in report
    assert "| alpha | 3 | 1 | 2 | 1 | 33.3% |" in report
    assert "| beta | 3 | 1 | 1 | 1 | 33.3% |" in report
    assert "| (untagged) | 1 | 1 | 1 | 0 | 100.0% |" in report

    assert "## By difficulty" in report
    assert "| easy | 2 | 2 | 2 | 0 | 100.0% |" in report
    assert "| medium | 1 | 0 | 1 | 0 | 0.0% |" in report
    assert "| hard | 2 | 0 | 0 | 1 | 0.0% |" in report

    assert "## By verdict" in report
    assert "| strict_match | 2 | 40.0% |" in report
    assert "| lenient_match | 1 | 20.0% |" in report
    assert "| mismatch | 1 | 20.0% |" in report
    assert "| error | 1 | 20.0% |" in report

    output_path = tmp_path / "report.md"
    write_markdown_report(output_path, results)
    assert output_path.read_text(encoding="utf-8") == report


def test_markdown_report_handles_no_results() -> None:
    report = generate_markdown_report([])

    assert "No case results recorded." in report
    assert "| 0 | 0 | 0 | 0 | n/a | n/a |" in report


def test_markdown_report_renders_provenance_and_execution_metrics() -> None:
    provenance = ReportProvenance(
        config="C0 (full_ddl, glossary=off, repair=off, cost_gate=off)",
        cases_file="eval/cases/m1_draft.yaml",
        split="dev",
        model="gemini-test",
        base_url_host="generativelanguage.googleapis.com",
        schema_fingerprint="a" * 64,
        statement_timeout="3s",
        max_rows=200,
    )

    report = generate_markdown_report(synthetic_results(), provenance=provenance)

    assert report.index("## Run provenance") < report.index("## Summary")
    assert "| Config | C0 (full_ddl, glossary=off, repair=off, cost_gate=off) |" in report
    assert "| Cases file | eval/cases/m1_draft.yaml |" in report
    assert "| Model | gemini-test |" in report
    assert "| Schema fingerprint | " + "a" * 64 + " |" in report
    assert "## Execution metrics" in report
    assert "| Valid SQL rate | 40.0% (2/5) |" in report
    assert "| Latency p50 | n/a |" in report
