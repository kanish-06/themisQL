"""Execution-based evaluation runner.

The runner calls the shared M3 orchestrator for every case, executes each gold
SQL on the same read-only snapshot and compares predicted and gold result sets
with the shared comparator. The default remains the frozen single-shot C0 preset;
``PipelineConfig.c0_repair()`` enables the bounded repair loop for an optional
comparison run. M4 adds C1 preset (pruned schema, single shot) and recall@k.
M5 adds C2 (glossary-aware pruned context). M6 adds C3 (pruned context +
glossary + bounded repair + EXPLAIN cost gate).
The production LLM client writes every response to its on-disk cache, so reruns
with the same prompt and provider hash do not call the model again.

Both predicted and gold SQL are guardrail-validated before the hardened
read-only executor runs the AST-serialized SQL.
"""

from __future__ import annotations

import math
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path

from themis_core.config import C0_CONFIG, C1_CONFIG, C2_CONFIG, C3_CONFIG, PipelineConfig
from themis_core.executor import DEFAULT_MAX_ROWS, ExecutionResult, execute_readonly
from themis_core.guardrails import validate_sql
from themis_core.pipeline import PipelineResult, PipelineStatus, run_pipeline
from themis_core.role_settings import StatementTimeout, load_statement_timeout
from themis_core.schema import SchemaSnapshot, introspect_analytics, schema_fingerprint
from themis_llm import LLMClient

from themis_eval.comparator import ResultSet, compare_results
from themis_eval.models import EvalCase, Split
from themis_eval.records import CaseResult, Verdict, write_results_jsonl
from themis_eval.report import ReportProvenance, write_markdown_report
from themis_eval.retrieval_eval import (
    RetrievalRecallSummary,
    evaluate_retrieval_recall,
)

DEFAULT_REPORT_DIRECTORY = Path("eval") / "reports"

C0Runner = Callable[..., PipelineResult]
ExecuteGoldSql = Callable[..., ExecutionResult]


@dataclass(frozen=True, slots=True)
class BaselineSummary:
    """Aggregate baseline metrics derived from per-case records."""

    total: int
    strict_correct: int
    lenient_correct: int
    errors: int
    valid_sql: int
    strict_accuracy: float | None
    lenient_accuracy: float | None
    valid_sql_rate: float | None
    mean_latency_ms: float | None
    latency_p50_ms: float | None
    latency_p95_ms: float | None
    # Schema retrieval recall@k (M4)
    recall_at_1: float | None = None
    recall_at_3: float | None = None
    recall_at_5: float | None = None
    recall_at_10: float | None = None


@dataclass(frozen=True, slots=True)
class BaselineRun:
    """One complete baseline run: results, metrics and provenance."""

    results: tuple[CaseResult, ...]
    summary: BaselineSummary
    provenance: ReportProvenance
    retrieval_recall: RetrievalRecallSummary | None = None


def run_baseline(
    cases: Sequence[EvalCase],
    *,
    target_database_url: str,
    llm_client: LLMClient,
    cases_file: Path | str = "",
    split: Split | None = None,
    max_rows: int = DEFAULT_MAX_ROWS,
    statement_timeout: StatementTimeout | str | None = None,
    schema_snapshot: SchemaSnapshot | None = None,
    config: PipelineConfig = C0_CONFIG,
    repair_wall_clock_seconds: float = 60.0,
    runner: C0Runner = run_pipeline,
    execute: ExecuteGoldSql = execute_readonly,
    app_database_url: str | None = None,
) -> BaselineRun:
    """Run the shared pipeline over ``cases`` and compare against gold SQL.

    If ``app_database_url`` is provided and config uses PRUNED schema mode,
    also computes schema retrieval recall@k.
    """

    if max_rows < 1:
        raise ValueError("max_rows must be at least 1")

    selected = [case for case in cases if split is None or case.split is split]
    snapshot = schema_snapshot or introspect_analytics(target_database_url)
    timeout = (
        statement_timeout
        if isinstance(statement_timeout, StatementTimeout)
        else load_statement_timeout(statement_timeout)
    )

    results = tuple(
        _run_case(
            case,
            target_database_url=target_database_url,
            llm_client=llm_client,
            snapshot=snapshot,
            timeout=timeout,
            max_rows=max_rows,
            config=config,
            repair_wall_clock_seconds=repair_wall_clock_seconds,
            runner=runner,
            execute=execute,
            app_database_url=app_database_url,
        )
        for case in selected
    )

    # Compute recall@k for PRUNED mode when app_database_url is provided
    retrieval_recall: RetrievalRecallSummary | None = None
    recall_at_1 = recall_at_3 = recall_at_5 = recall_at_10 = None
    if config.schema_mode.value == "pruned" and app_database_url:
        # Extract retrieved tables from results
        retrieved_tables_by_case: dict[str, list[str]] = {}
        for result in results:
            retrieved_tables_by_case[result.case_id] = list(result.tables_used)

        retrieval_recall = evaluate_retrieval_recall(
            selected, retrieved_tables_by_case, ks=(1, 3, 5, 10)
        )
        recall_at_1 = retrieval_recall.mean_recall_at_1
        recall_at_3 = retrieval_recall.mean_recall_at_3
        recall_at_5 = retrieval_recall.mean_recall_at_5
        recall_at_10 = retrieval_recall.mean_recall_at_10

    summary = BaselineSummary(
        total=len(results),
        strict_correct=sum(1 for item in results if item.strict_correct),
        lenient_correct=sum(1 for item in results if item.lenient_correct),
        errors=sum(1 for item in results if item.verdict is Verdict.ERROR),
        valid_sql=sum(
            1 for item in results if item.predicted_sql is not None and item.error is None
        ),
        strict_accuracy=_ratio(sum(1 for item in results if item.strict_correct), len(results)),
        lenient_accuracy=_ratio(sum(1 for item in results if item.lenient_correct), len(results)),
        valid_sql_rate=_ratio(
            sum(1 for item in results if item.predicted_sql is not None and item.error is None),
            len(results),
        ),
        mean_latency_ms=_mean_latency(results),
        latency_p50_ms=_percentile_latency(results, 0.50),
        latency_p95_ms=_percentile_latency(results, 0.95),
        recall_at_1=recall_at_1,
        recall_at_3=recall_at_3,
        recall_at_5=recall_at_5,
        recall_at_10=recall_at_10,
    )
    provenance = ReportProvenance(
        config=_config_label(config),
        cases_file=str(cases_file),
        split=split.value if split is not None else "all",
        model=str(getattr(llm_client, "model", "unknown")),
        base_url_host=str(getattr(llm_client, "base_url_host", "unknown")),
        schema_fingerprint=schema_fingerprint(snapshot),
        statement_timeout=timeout.raw,
        max_rows=max_rows,
    )
    return BaselineRun(
        results=results,
        summary=summary,
        provenance=provenance,
        retrieval_recall=retrieval_recall,
    )


def _config_label(config: PipelineConfig) -> str:
    if config is C0_CONFIG or (
        not config.repair
        and not config.glossary
        and not config.cost_gate
        and config.schema_mode.value == "full_ddl"
    ):
        return "C0 (full_ddl, glossary=off, repair=off, cost_gate=off)"
    if config is C1_CONFIG or (
        not config.repair
        and not config.glossary
        and not config.cost_gate
        and config.schema_mode.value == "pruned"
    ):
        return "C1 (pruned, glossary=off, repair=off, cost_gate=off)"
    if config is C2_CONFIG or (
        not config.repair
        and config.glossary
        and not config.cost_gate
        and config.schema_mode.value == "pruned"
    ):
        return "C2 (pruned, glossary=on, repair=off, cost_gate=off)"
    if config is C3_CONFIG or (
        config.repair
        and config.glossary
        and config.cost_gate
        and config.schema_mode.value == "pruned"
    ):
        return "C3 (pruned, glossary=on, repair=on, cost_gate=on)"
    return (
        f"Custom (schema={config.schema_mode.value}, "
        f"glossary={'on' if config.glossary else 'off'}, "
        f"repair={'on' if config.repair else 'off'}, "
        f"cost_gate={'on' if config.cost_gate else 'off'})"
    )


def summarize_results(results: Sequence[CaseResult]) -> BaselineSummary:
    """Compute strict/lenient accuracy, valid-SQL rate and latency metrics.

    Legacy function without recall@k (M4 adds recall@k in run_baseline).
    """
    return BaselineSummary(
        total=len(results),
        strict_correct=sum(1 for item in results if item.strict_correct),
        lenient_correct=sum(1 for item in results if item.lenient_correct),
        errors=sum(1 for item in results if item.verdict is Verdict.ERROR),
        valid_sql=sum(
            1 for item in results if item.predicted_sql is not None and item.error is None
        ),
        strict_accuracy=_ratio(sum(1 for item in results if item.strict_correct), len(results)),
        lenient_accuracy=_ratio(sum(1 for item in results if item.lenient_correct), len(results)),
        valid_sql_rate=_ratio(
            sum(1 for item in results if item.predicted_sql is not None and item.error is None),
            len(results),
        ),
        mean_latency_ms=_mean_latency(results),
        latency_p50_ms=_percentile_latency(results, 0.50),
        latency_p95_ms=_percentile_latency(results, 0.95),
    )


def write_baseline_reports(
    run: BaselineRun,
    *,
    markdown_path: Path,
    jsonl_path: Path,
) -> None:
    """Write the Markdown report and per-case JSONL records."""

    write_results_jsonl(jsonl_path, run.results)
    write_markdown_report(
        markdown_path,
        run.results,
        provenance=run.provenance,
        retrieval_recall=run.retrieval_recall,
    )


def _run_case(
    case: EvalCase,
    *,
    target_database_url: str,
    llm_client: LLMClient,
    snapshot: SchemaSnapshot,
    timeout: StatementTimeout,
    max_rows: int,
    config: PipelineConfig,
    repair_wall_clock_seconds: float,
    runner: C0Runner,
    execute: ExecuteGoldSql,
    app_database_url: str | None = None,
) -> CaseResult:
    try:
        gold_results = [
            _result_set(
                execute(
                    target_database_url,
                    validate_sql(sql, snapshot, max_rows=max_rows),
                    max_rows=max_rows,
                    statement_timeout=timeout,
                )
            )
            for sql in case.gold_sql
        ]
    except Exception as exc:
        return _error_result(case, f"gold SQL execution failed: {_detail(exc)}")

    # Create drift check config for PRUNED mode
    drift_check = None
    if config.schema_mode.value == "pruned" and app_database_url:
        from themis_core.pipeline import DriftCheckConfig

        drift_check = DriftCheckConfig(
            app_database_url=app_database_url,
            check_at_startup=False,
            check_pre_execution=True,
            fail_on_drift=False,
        )

    try:
        runner_kwargs: dict[str, object] = {}
        if app_database_url is not None:
            runner_kwargs["app_database_url"] = app_database_url
        prediction = runner(
            case.question,
            target_database_url=target_database_url,
            llm_client=llm_client,
            max_rows=max_rows,
            statement_timeout=timeout,
            schema_snapshot=snapshot,
            execute=execute,
            config=config,
            wall_clock_seconds=repair_wall_clock_seconds,
            drift_check=drift_check,
            **runner_kwargs,
        )
    except Exception as exc:
        return _error_result(case, f"{type(exc).__name__}: {_detail(exc)}")

    if prediction.status is PipelineStatus.NEEDS_CLARIFICATION or prediction.sql is None:
        return CaseResult(
            case_id=case.id,
            split=case.split,
            tags=case.tags,
            difficulty=case.difficulty,
            expected_behavior=case.expected_behavior,
            verdict=Verdict.MISMATCH,
            strict_correct=False,
            lenient_correct=False,
            predicted_sql=None,
            tables_used=list(prediction.tables_used),
            error="LLM returned no SQL",
            latency_ms=prediction.total_latency_ms,
        )

    predicted = ResultSet.from_rows(prediction.columns, prediction.rows)
    strict_correct = False
    lenient_correct = False
    for gold in gold_results:
        comparison = compare_results(
            gold,
            predicted,
            order_sensitive=case.order_sensitive,
            numeric_tolerance=case.numeric_tolerance,
        )
        strict_correct = strict_correct or comparison.strict_match
        lenient_correct = lenient_correct or comparison.lenient_match

    verdict = (
        Verdict.STRICT_MATCH
        if strict_correct
        else Verdict.LENIENT_MATCH
        if lenient_correct
        else Verdict.MISMATCH
    )
    return CaseResult(
        case_id=case.id,
        split=case.split,
        tags=case.tags,
        difficulty=case.difficulty,
        expected_behavior=case.expected_behavior,
        verdict=verdict,
        strict_correct=strict_correct,
        lenient_correct=lenient_correct,
        predicted_sql=prediction.sql,
        tables_used=list(prediction.tables_used),
        error=None,
        latency_ms=prediction.total_latency_ms,
    )


def _error_result(case: EvalCase, message: str) -> CaseResult:
    return CaseResult(
        case_id=case.id,
        split=case.split,
        tags=case.tags,
        difficulty=case.difficulty,
        expected_behavior=case.expected_behavior,
        verdict=Verdict.ERROR,
        strict_correct=False,
        lenient_correct=False,
        tables_used=[],
        error=message,
    )


def _result_set(result: ExecutionResult) -> ResultSet:
    return ResultSet.from_rows(result.columns, result.rows)


def _ratio(numerator: int, denominator: int) -> float | None:
    return None if denominator == 0 else numerator / denominator


def _mean_latency(results: Sequence[CaseResult]) -> float | None:
    latencies = [r.latency_ms for r in results if r.latency_ms is not None]
    if not latencies:
        return None
    return math.fsum(latencies) / len(latencies)


def _percentile_latency(results: Sequence[CaseResult], fraction: float) -> float | None:
    latencies = sorted(r.latency_ms for r in results if r.latency_ms is not None)
    if not latencies:
        return None
    index = max(0, math.ceil(fraction * len(latencies)) - 1)
    return float(latencies[index])


def _percentile(values: Sequence[float], fraction: float) -> float | None:
    if not values:
        return None
    index = max(0, math.ceil(fraction * len(values)) - 1)
    return float(values[index])


def _detail(exc: Exception) -> str:
    text = str(exc).strip()
    first_line = text.splitlines()[0] if text else type(exc).__name__
    return first_line[:500]
