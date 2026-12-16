"""themisQL benchmark cases, comparator, validation, runner and reports."""

from themis_eval.baseline import (
    BaselineRun,
    BaselineSummary,
    run_baseline,
    summarize_results,
    write_baseline_reports,
)
from themis_eval.comparator import (
    DEFAULT_NUMERIC_TOLERANCE,
    ComparisonResult,
    ResultSet,
    compare_results,
)
from themis_eval.loader import load_cases
from themis_eval.models import (
    Difficulty,
    EvalCase,
    ExpectedBehavior,
    Split,
    ValidationStatus,
)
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
from themis_eval.retrieval_eval import (
    RetrievalRecallResult,
    RetrievalRecallSummary,
    compute_recall_at_k,
    evaluate_retrieval_recall,
    extract_tables_from_gold_case,
    extract_tables_from_sql,
    format_recall_summary,
)
from themis_eval.validation import (
    DEFAULT_VALIDATION_MAX_ROWS,
    ValidationOutcome,
    update_validation_statuses,
    validate_case,
    validate_cases,
    validation_statuses,
)

__all__ = [
    "DEFAULT_NUMERIC_TOLERANCE",
    "DEFAULT_VALIDATION_MAX_ROWS",
    "BaselineRun",
    "BaselineSummary",
    "CaseResult",
    "ComparisonResult",
    "Difficulty",
    "EvalCase",
    "ExpectedBehavior",
    "ReportProvenance",
    "ResultSet",
    "RetrievalRecallResult",
    "RetrievalRecallSummary",
    "Split",
    "ValidationOutcome",
    "ValidationStatus",
    "Verdict",
    "compare_results",
    "compute_recall_at_k",
    "evaluate_retrieval_recall",
    "extract_tables_from_gold_case",
    "extract_tables_from_sql",
    "format_recall_summary",
    "generate_markdown_report",
    "load_cases",
    "load_results_jsonl",
    "run_baseline",
    "summarize_results",
    "update_validation_statuses",
    "validate_case",
    "validate_cases",
    "validation_statuses",
    "write_baseline_reports",
    "write_markdown_report",
    "write_results_jsonl",
]
