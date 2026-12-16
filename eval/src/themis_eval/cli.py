"""Command-line entry point for gold validation and the C0/C1/C2/C3 baseline.

Examples::

    themis-eval validate --cases eval/cases/m1_draft.yaml --write
    themis-eval baseline --cases eval/cases/m1_draft.yaml --split dev
    themis-eval baseline --cases eval/cases/m1_draft.yaml --split dev --config c3

The baseline needs ``TARGET_DATABASE_URL`` plus ``LLM_BASE_URL``,
``LLM_API_KEY`` and ``LLM_MODEL`` in the environment (a local ``.env`` is not
loaded automatically). ``c1``, ``c2`` and ``c3`` also need
``APP_DATABASE_URL`` (or ``--app-database-url``) for the schema index and
pruned context. Predicted and gold SQL pass the AST guardrail engine before
the hardened read-only executor runs them.
"""

from __future__ import annotations

import argparse
import os
import sys
from collections.abc import Sequence
from pathlib import Path

from themis_core.config import C0_CONFIG, C0_REPAIR_CONFIG, C1_CONFIG, C2_CONFIG, C3_CONFIG
from themis_core.executor import DEFAULT_MAX_ROWS
from themis_core.role_settings import load_statement_timeout
from themis_llm import LLMConfigurationError, OpenAICompatibleLLMClient

from themis_eval.baseline import (
    DEFAULT_REPORT_DIRECTORY,
    BaselineSummary,
    run_baseline,
    write_baseline_reports,
)
from themis_eval.loader import load_cases
from themis_eval.models import Split
from themis_eval.validation import (
    DEFAULT_VALIDATION_MAX_ROWS,
    update_validation_statuses,
    validate_cases,
    validation_statuses,
)

DEFAULT_CASES = Path("eval") / "cases" / "m1_draft.yaml"
DEFAULT_BASELINE_JSONL = DEFAULT_REPORT_DIRECTORY / "c0_baseline.jsonl"
DEFAULT_BASELINE_MARKDOWN = DEFAULT_REPORT_DIRECTORY / "c0_baseline.md"


def main(argv: Sequence[str] | None = None) -> int:
    """Parse a subcommand, run it and return a process exit code."""

    parser = _build_parser()
    args = parser.parse_args(argv)

    if args.command == "validate":
        return _run_validate(args)
    if args.command == "baseline":
        return _run_baseline(args)
    parser.error("a subcommand is required")
    return 2


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="themis-eval",
        description="Validate gold SQL and run the themisQL C0 baseline.",
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    validate = subparsers.add_parser(
        "validate",
        help="execute every gold SQL twice and optionally persist statuses",
    )
    _add_common_case_arguments(validate)
    validate.add_argument(
        "--max-rows",
        type=int,
        default=DEFAULT_VALIDATION_MAX_ROWS,
        help="row cap used to detect truncated gold results (default: %(default)s)",
    )
    validate.add_argument(
        "--write",
        action="store_true",
        help="line-preservingly update validation_status in the case file",
    )

    baseline = subparsers.add_parser(
        "baseline",
        help="run the C0/C1 baseline and write Markdown + JSONL reports",
    )
    _add_common_case_arguments(baseline)
    baseline.add_argument(
        "--config",
        choices=["c0", "c1", "c2", "c3"],
        default="c0",
        help=(
            "pipeline config preset: c0 (full_ddl), c1 (pruned), "
            "c2 (pruned + glossary), or c3 (pruned + glossary + repair + cost gate) "
            "(default: %(default)s)"
        ),
    )
    baseline.add_argument(
        "--app-database-url",
        default=None,
        help="app DB DSN for schema index (required for c1/c2/c3, default: APP_DATABASE_URL)",
    )
    baseline.add_argument(
        "--split",
        choices=[split.value for split in Split],
        default=Split.DEV.value,
        help="only run cases in this split (default: %(default)s)",
    )
    baseline.add_argument(
        "--max-rows",
        type=int,
        default=DEFAULT_MAX_ROWS,
        help="row cap passed to the executor (default: %(default)s)",
    )
    baseline.add_argument(
        "--repair",
        action="store_true",
        help="enable the M3 bounded repair loop (default: single-shot)",
    )
    baseline.add_argument(
        "--repair-wall-clock-seconds",
        type=float,
        default=60.0,
        help="wall-clock cap for the repair loop (default: %(default)s)",
    )
    baseline.add_argument(
        "--cache-dir",
        type=Path,
        default=None,
        help="override THEMIS_LLM_CACHE_DIR / ~/.cache/themisql/llm",
    )
    baseline.add_argument(
        "--markdown",
        type=Path,
        default=DEFAULT_BASELINE_MARKDOWN,
        help="Markdown report path (default: %(default)s)",
    )
    baseline.add_argument(
        "--jsonl",
        type=Path,
        default=DEFAULT_BASELINE_JSONL,
        help="per-case JSONL path (default: %(default)s)",
    )
    return parser


def _add_common_case_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--cases",
        type=Path,
        default=DEFAULT_CASES,
        help="case YAML file (default: %(default)s)",
    )
    parser.add_argument(
        "--target-database-url",
        default=None,
        help="read-only analytics DSN (default: TARGET_DATABASE_URL)",
    )


def _run_validate(args: argparse.Namespace) -> int:
    dsn = _resolve_dsn(args.target_database_url)
    cases = load_cases(args.cases)
    outcomes = validate_cases(
        cases,
        target_database_url=dsn,
        max_rows=args.max_rows,
        statement_timeout=load_statement_timeout(),
    )

    for outcome in outcomes:
        print(f"{outcome.status.value:11} {outcome.case_id}: {outcome.message}")
    valid = sum(1 for outcome in outcomes if outcome.is_valid)
    print(f"validated {valid}/{len(outcomes)} cases")

    if args.write:
        update_validation_statuses(args.cases, validation_statuses(outcomes))
        print(f"updated validation_status in {args.cases}")

    return 0 if valid == len(outcomes) else 1


def _run_baseline(args: argparse.Namespace) -> int:
    dsn = _resolve_dsn(args.target_database_url)
    cases = load_cases(args.cases)
    try:
        llm_client = OpenAICompatibleLLMClient(cache_dir=args.cache_dir)
    except LLMConfigurationError as exc:
        print(f"LLM configuration error: {exc}", file=sys.stderr)
        return 2

    # Select config preset
    if args.config == "c1":
        config = C1_CONFIG
    elif args.config == "c2":
        config = C2_CONFIG
    elif args.config == "c3":
        config = C3_CONFIG
    elif args.repair:
        config = C0_REPAIR_CONFIG
    else:
        config = C0_CONFIG

    # Resolve app_database_url for C1, C2 and C3 (all use pruned schema)
    app_database_url = None
    if args.config in ("c1", "c2", "c3"):
        app_database_url = args.app_database_url or os.environ.get("APP_DATABASE_URL")
        if not app_database_url:
            print(
                f"APP_DATABASE_URL is required for --config {args.config} "
                "(pass --app-database-url or set APP_DATABASE_URL)",
                file=sys.stderr,
            )
            return 2

    run = run_baseline(
        cases,
        target_database_url=dsn,
        llm_client=llm_client,
        cases_file=args.cases,
        split=Split(args.split),
        max_rows=args.max_rows,
        statement_timeout=load_statement_timeout(),
        config=config,
        repair_wall_clock_seconds=args.repair_wall_clock_seconds,
        app_database_url=app_database_url,
    )
    write_baseline_reports(run, markdown_path=args.markdown, jsonl_path=args.jsonl)
    _print_summary(run.summary)
    if run.retrieval_recall:
        print(f"recall@1: {run.retrieval_recall.mean_recall_at_1:.3f}")
        print(f"recall@3: {run.retrieval_recall.mean_recall_at_3:.3f}")
        print(f"recall@5: {run.retrieval_recall.mean_recall_at_5:.3f}")
        print(f"recall@10: {run.retrieval_recall.mean_recall_at_10:.3f}")
    print(f"wrote {args.markdown}")
    print(f"wrote {args.jsonl}")
    return 0


def _resolve_dsn(explicit: str | None) -> str:
    dsn = explicit or os.environ.get("TARGET_DATABASE_URL")
    if not dsn:
        raise SystemExit("TARGET_DATABASE_URL is required or pass --target-database-url")
    return dsn


def _print_summary(summary: BaselineSummary) -> None:
    print(
        f"C0 baseline: {summary.total} cases; "
        f"strict {summary.strict_correct}/{summary.total} "
        f"({_ratio_text(summary.strict_accuracy)}); "
        f"lenient {summary.lenient_correct}/{summary.total} "
        f"({_ratio_text(summary.lenient_accuracy)}); "
        f"valid SQL {summary.valid_sql}/{summary.total} "
        f"({_ratio_text(summary.valid_sql_rate)}); "
        f"errors {summary.errors}"
    )
    print(
        f"latency: mean {_ms_text(summary.mean_latency_ms)}, "
        f"p50 {_ms_text(summary.latency_p50_ms)}, "
        f"p95 {_ms_text(summary.latency_p95_ms)}"
    )


def _ratio_text(value: float | None) -> str:
    return "n/a" if value is None else f"{value * 100.0:.1f}%"


def _ms_text(value: float | None) -> str:
    return "n/a" if value is None else f"{value:.1f} ms"


if __name__ == "__main__":
    sys.exit(main())
