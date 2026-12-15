"""Markdown report generation grouped by split, tag, difficulty and verdict."""

from collections import Counter
from collections.abc import Callable, Sequence
from pathlib import Path

from themis_eval.models import Difficulty, Split
from themis_eval.records import CaseResult, Verdict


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


def generate_markdown_report(results: Sequence[CaseResult]) -> str:
    """Render a deterministic Markdown report for per-case result records."""

    total = len(results)
    strict_correct = sum(1 for item in results if item.strict_correct)
    lenient_correct = sum(1 for item in results if item.lenient_correct)
    errors = sum(1 for item in results if item.verdict is Verdict.ERROR)

    lines = [
        "# themisQL Evaluation Report",
        "",
        "## Summary",
        "",
        "| Cases | Strict correct | Lenient correct | Errors | "
        "Strict accuracy | Lenient accuracy |",
        "| ---: | ---: | ---: | ---: | ---: | ---: |",
        f"| {total} | {strict_correct} | {lenient_correct} | {errors} | "
        f"{_accuracy(strict_correct, total)} | {_accuracy(lenient_correct, total)} |",
        "",
    ]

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


def write_markdown_report(path: Path, results: Sequence[CaseResult]) -> None:
    """Write the Markdown report to ``path``."""

    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(generate_markdown_report(results), encoding="utf-8")
