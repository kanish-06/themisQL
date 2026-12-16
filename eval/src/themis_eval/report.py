"""Markdown report generation grouped by split, tag, difficulty and verdict."""

import math
from collections import Counter
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path

from themis_eval.models import Difficulty, Split
from themis_eval.records import CaseResult, Verdict
from themis_eval.retrieval_eval import RetrievalRecallSummary, format_recall_summary


@dataclass(frozen=True, slots=True)
class ReportProvenance:
    """Reproducibility metadata rendered above a run report."""

    config: str
    cases_file: str
    split: str
    model: str
    base_url_host: str
    schema_fingerprint: str
    statement_timeout: str
    max_rows: int


def _accuracy(correct: int, total: int) -> str:
    if total == 0:
        return "n/a"
    return f"{100.0 * correct / total:.1f}%"


def _summary_rows(
    results: Sequence[CaseResult],
    group_name: str,
    grouper: Callable[[CaseResult], list[str]],
    order: list[str] | None = None,
) -> list[str]:
    grouped: dict[str, list[CaseResult]] = {}
    for result in results:
        for key in grouper(result):
            grouped.setdefault(key, []).append(result)

    keys = [key for key in order if key in grouped] if order is not None else sorted(grouped)
    keys.extend(sorted(key for key in grouped if key not in keys))

    rows = [
        f"| {group_name} | Cases | Strict correct | Lenient correct | Errors | Strict accuracy |",
        "| --- | ---: | ---: | ---: | ---: | ---: |",
    ]
    for key in keys:
        group = grouped[key]
        total = len(group)
        strict_correct = sum(1 for item in group if item.strict_correct)
        lenient_correct = sum(1 for item in group if item.lenient_correct)
        errors = sum(1 for item in group if item.verdict is Verdict.ERROR)
        rows.append(
            f"| {key} | {total} | {strict_correct} | {lenient_correct} | {errors} | "
            f"{_accuracy(strict_correct, total)} |"
        )
    return rows


def generate_markdown_report(
    results: Sequence[CaseResult],
    *,
    provenance: ReportProvenance | None = None,
    retrieval_recall: RetrievalRecallSummary | None = None,
) -> str:
    """Render a deterministic Markdown report for per-case result records."""

    total = len(results)
    strict_correct = sum(1 for item in results if item.strict_correct)
    lenient_correct = sum(1 for item in results if item.lenient_correct)
    errors = sum(1 for item in results if item.verdict is Verdict.ERROR)

    lines = ["# themisQL Evaluation Report", ""]
    if provenance is not None:
        lines.extend(_provenance_lines(provenance))
        lines.append("")

    lines.extend(
        [
            "## Summary",
            "",
            "| Cases | Strict correct | Lenient correct | Errors | "
            "Strict accuracy | Lenient accuracy |",
            "| ---: | ---: | ---: | ---: | ---: | ---: |",
            f"| {total} | {strict_correct} | {lenient_correct} | {errors} | "
            f"{_accuracy(strict_correct, total)} | {_accuracy(lenient_correct, total)} |",
            "",
            "## Execution metrics",
            "",
            *_execution_metric_lines(results),
            "",
        ]
    )

    if retrieval_recall is not None:
        lines.append(format_recall_summary(retrieval_recall))
        lines.append("")

    if total == 0:
        lines.extend(["No case results recorded.", ""])
        return "\n".join(lines)

    split_order = [split.value for split in Split]
    difficulty_order = [difficulty.value for difficulty in Difficulty]

    lines.extend(["## By split", ""])
    lines.extend(_summary_rows(results, "Split", lambda item: [item.split.value], split_order))
    lines.append("")

    lines.extend(["## By tag", ""])
    lines.extend(_summary_rows(results, "Tag", lambda item: item.tags or ["(untagged)"]))
    lines.append("")

    lines.extend(["## By difficulty", ""])
    lines.extend(
        _summary_rows(
            results,
            "Difficulty",
            lambda item: [item.difficulty.value],
            difficulty_order,
        )
    )
    lines.append("")

    lines.extend(["## By verdict", ""])
    lines.extend(
        [
            "| Verdict | Cases | Share |",
            "| --- | ---: | ---: |",
        ]
    )
    verdict_counts = Counter(item.verdict for item in results)
    for verdict in Verdict:
        count = verdict_counts.get(verdict, 0)
        lines.append(f"| {verdict.value} | {count} | {_accuracy(count, total)} |")
    lines.append("")
    return "\n".join(lines)


def write_markdown_report(
    path: Path,
    results: Sequence[CaseResult],
    *,
    provenance: ReportProvenance | None = None,
    retrieval_recall: RetrievalRecallSummary | None = None,
) -> None:
    """Write the Markdown report to ``path``."""

    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(
        generate_markdown_report(results, provenance=provenance, retrieval_recall=retrieval_recall),
        encoding="utf-8",
    )


def _provenance_lines(provenance: ReportProvenance) -> list[str]:
    return [
        "## Run provenance",
        "",
        "| Field | Value |",
        "| --- | --- |",
        f"| Config | {provenance.config} |",
        f"| Cases file | {provenance.cases_file} |",
        f"| Split | {provenance.split} |",
        f"| Model | {provenance.model} |",
        f"| Provider host | {provenance.base_url_host} |",
        f"| Schema fingerprint | {provenance.schema_fingerprint} |",
        f"| Statement timeout | {provenance.statement_timeout} |",
        f"| Max rows | {provenance.max_rows} |",
    ]


def _execution_metric_lines(results: Sequence[CaseResult]) -> list[str]:
    total = len(results)
    valid_sql = sum(1 for item in results if item.predicted_sql is not None and item.error is None)
    latencies = sorted(item.latency_ms for item in results if item.latency_ms is not None)
    p50 = _percentile(latencies, 0.50)
    p95 = _percentile(latencies, 0.95)
    return [
        "| Metric | Value |",
        "| --- | ---: |",
        f"| Valid SQL rate | {_accuracy(valid_sql, total)} ({valid_sql}/{total}) |",
        f"| Latency p50 | {_format_ms(p50)} |",
        f"| Latency p95 | {_format_ms(p95)} |",
    ]


def _percentile(values: Sequence[float], fraction: float) -> float | None:
    if not values:
        return None
    index = max(0, math.ceil(fraction * len(values)) - 1)
    return float(values[index])


def _format_ms(value: float | None) -> str:
    return "n/a" if value is None else f"{value:.1f} ms"
