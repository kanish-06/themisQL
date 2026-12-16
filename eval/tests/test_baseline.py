"""Tests for the C0 baseline runner, summary and report provenance."""

from pathlib import Path
from typing import Any

from themis_core.config import C3_CONFIG
from themis_core.executor import ExecutionError, ExecutionResult
from themis_core.guardrails import ValidatedSQL
from themis_core.role_settings import StatementTimeout
from themis_core.schema import SchemaColumn, SchemaSnapshot, SchemaView
from themis_eval.baseline import (
    BaselineRun,
    BaselineSummary,
    _config_label,
    run_baseline,
    summarize_results,
    write_baseline_reports,
)
from themis_eval.models import Difficulty, EvalCase, Split
from themis_eval.records import CaseResult, Verdict, load_results_jsonl
from themis_eval.report import ReportProvenance
from themis_llm import LLMRequest, LLMResponse

DSN = "postgresql://test/db"
GOLD_SQL = "SELECT count(*) FROM analytics.products"
PREDICTED_SQL = "SELECT count(*) AS product_count FROM analytics.products"
GOLD_VALIDATED_SQL = "SELECT COUNT(*) FROM analytics.products LIMIT 200"
PREDICTED_VALIDATED_SQL = "SELECT COUNT(*) AS product_count FROM analytics.products LIMIT 200"


class _FakeLLM:
    model = "test-model"
    base_url_host = "llm.example"

    def __init__(self, response: LLMResponse | Exception) -> None:
        self._response = response
        self.requests: list[LLMRequest] = []

    def generate(self, request: LLMRequest) -> LLMResponse:
        self.requests.append(request)
        if isinstance(self._response, Exception):
            raise self._response
        return self._response


def _snapshot() -> SchemaSnapshot:
    return SchemaSnapshot(
        views=(
            SchemaView(
                name="products",
                comment="Curated products",
                columns=(
                    SchemaColumn(
                        name="product_id",
                        data_type="integer",
                        not_null=True,
                        comment=None,
                    ),
                ),
            ),
        )
    )


def _case(case_id: str = "case-1") -> EvalCase:
    return EvalCase.model_validate(
        {
            "id": case_id,
            "split": "dev",
            "question": "How many products are in the catalog?",
            "gold_sql": [GOLD_SQL],
            "tags": ["single_table"],
            "difficulty": "easy",
            "order_sensitive": False,
        }
    )


def _result(columns: tuple[str, ...], rows: tuple[tuple[Any, ...], ...]) -> ExecutionResult:
    return ExecutionResult(
        columns=columns,
        rows=rows,
        truncated=False,
        row_count=len(rows),
        elapsed_ms=2.0,
    )


def _executor_for(
    gold: ExecutionResult | Exception,
    predicted: ExecutionResult,
) -> tuple[Any, list[str]]:
    calls: list[str] = []

    def execute(
        dsn: str,
        sql: ValidatedSQL,
        *,
        max_rows: int,
        statement_timeout: StatementTimeout,
        app_database_url: str | None = None,
    ) -> ExecutionResult:
        calls.append(sql.sql)
        if sql.sql == GOLD_VALIDATED_SQL:
            if isinstance(gold, Exception):
                raise gold
            return gold
        return predicted

    return execute, calls


def _timeout() -> StatementTimeout:
    return StatementTimeout(raw="3s", seconds=3.0)


def test_run_baseline_marks_strict_match_and_records_provenance() -> None:
    llm = _FakeLLM(LLMResponse(sql=PREDICTED_SQL, tables_used=[], assumptions=[]))
    execute, calls = _executor_for(
        _result(("count",), ((160,),)),
        _result(("product_count",), ((160,),)),
    )

    run = run_baseline(
        [_case()],
        target_database_url=DSN,
        llm_client=llm,
        cases_file="eval/cases/test.yaml",
        split=Split.DEV,
        statement_timeout=_timeout(),
        schema_snapshot=_snapshot(),
        execute=execute,
    )

    assert calls == [GOLD_VALIDATED_SQL, PREDICTED_VALIDATED_SQL]
    assert len(llm.requests) == 1
    assert run.results[0].verdict is Verdict.STRICT_MATCH
    assert run.results[0].strict_correct is True
    assert run.results[0].lenient_correct is True
    assert run.summary.strict_accuracy == 1.0
    assert run.summary.valid_sql_rate == 1.0
    assert run.provenance.config.startswith("C0")
    assert run.provenance.cases_file == "eval/cases/test.yaml"
    assert run.provenance.split == "dev"
    assert run.provenance.model == "test-model"
    assert run.provenance.base_url_host == "llm.example"
    assert run.provenance.statement_timeout == "3s"
    assert len(run.provenance.schema_fingerprint) == 64


def test_run_baseline_reports_lenient_and_mismatch_verdicts() -> None:
    llm = _FakeLLM(LLMResponse(sql=PREDICTED_SQL, tables_used=[], assumptions=[]))

    lenient_execute, _ = _executor_for(
        _result(("count",), ((160,),)),
        _result(("product_count", "extra"), ((160, "note"),)),
    )
    lenient = run_baseline(
        [_case("lenient")],
        target_database_url=DSN,
        llm_client=llm,
        statement_timeout=_timeout(),
        schema_snapshot=_snapshot(),
        execute=lenient_execute,
    )

    mismatch_execute, _ = _executor_for(
        _result(("count",), ((160,),)),
        _result(("product_count",), ((161,),)),
    )
    mismatch = run_baseline(
        [_case("mismatch")],
        target_database_url=DSN,
        llm_client=llm,
        statement_timeout=_timeout(),
        schema_snapshot=_snapshot(),
        execute=mismatch_execute,
    )

    assert lenient.results[0].verdict is Verdict.LENIENT_MATCH
    assert lenient.results[0].strict_correct is False
    assert lenient.results[0].lenient_correct is True
    assert mismatch.results[0].verdict is Verdict.MISMATCH
    assert mismatch.results[0].lenient_correct is False


def test_run_baseline_records_gold_and_llm_errors() -> None:
    gold_error_execute, _ = _executor_for(
        ExecutionError("relation does not exist"),
        _result(("product_count",), ((160,),)),
    )
    good_execute, _ = _executor_for(
        _result(("count",), ((160,),)),
        _result(("product_count",), ((160,),)),
    )
    llm = _FakeLLM(LLMResponse(sql=PREDICTED_SQL, tables_used=[], assumptions=[]))
    gold_error = run_baseline(
        [_case("gold-error")],
        target_database_url=DSN,
        llm_client=llm,
        statement_timeout=_timeout(),
        schema_snapshot=_snapshot(),
        execute=gold_error_execute,
    )

    llm_error = run_baseline(
        [_case("llm-error")],
        target_database_url=DSN,
        llm_client=_FakeLLM(RuntimeError("provider unavailable")),
        statement_timeout=_timeout(),
        schema_snapshot=_snapshot(),
        execute=good_execute,
    )

    assert gold_error.results[0].verdict is Verdict.ERROR
    assert "gold SQL execution failed" in str(gold_error.results[0].error)
    assert llm_error.results[0].verdict is Verdict.ERROR
    assert "RuntimeError" in str(llm_error.results[0].error)
    assert llm_error.summary.valid_sql == 0


def test_run_baseline_marks_missing_sql_as_mismatch() -> None:
    llm = _FakeLLM(LLMResponse(sql=None, tables_used=[], assumptions=["ambiguous"]))
    execute, calls = _executor_for(
        _result(("count",), ((160,),)),
        _result(("product_count",), ((160,),)),
    )

    run = run_baseline(
        [_case()],
        target_database_url=DSN,
        llm_client=llm,
        statement_timeout=_timeout(),
        schema_snapshot=_snapshot(),
        execute=execute,
    )

    assert calls == [GOLD_VALIDATED_SQL]
    assert run.results[0].verdict is Verdict.MISMATCH
    assert run.results[0].error == "LLM returned no SQL"
    assert run.summary.valid_sql == 0


def test_summarize_results_computes_rates_and_percentiles() -> None:
    results = [
        CaseResult(
            case_id=f"c{index}",
            split=Split.DEV,
            difficulty=Difficulty.EASY,
            verdict=Verdict.STRICT_MATCH if index < 2 else Verdict.MISMATCH,
            strict_correct=index < 2,
            lenient_correct=index < 3,
            predicted_sql="SELECT 1",
            latency_ms=latency,
        )
        for index, latency in enumerate([10.0, 20.0, 30.0, 40.0])
    ]
    results.append(
        CaseResult(
            case_id="error",
            split=Split.DEV,
            difficulty=Difficulty.HARD,
            verdict=Verdict.ERROR,
            error="boom",
            latency_ms=100.0,
        )
    )

    summary = summarize_results(results)

    assert summary.total == 5
    assert summary.strict_correct == 2
    assert summary.lenient_correct == 3
    assert summary.errors == 1
    assert summary.valid_sql == 4
    assert summary.strict_accuracy == 0.4
    assert summary.lenient_accuracy == 0.6
    assert summary.valid_sql_rate == 0.8
    assert summary.mean_latency_ms == 40.0
    assert summary.latency_p50_ms == 30.0
    assert summary.latency_p95_ms == 100.0


def test_write_baseline_reports_writes_jsonl_and_provenance(tmp_path: Path) -> None:
    llm = _FakeLLM(LLMResponse(sql=PREDICTED_SQL, tables_used=[], assumptions=[]))
    execute, _ = _executor_for(
        _result(("count",), ((160,),)),
        _result(("product_count",), ((160,),)),
    )
    run = run_baseline(
        [_case()],
        target_database_url=DSN,
        llm_client=llm,
        cases_file="eval/cases/test.yaml",
        split=Split.DEV,
        statement_timeout=_timeout(),
        schema_snapshot=_snapshot(),
        execute=execute,
    )
    markdown_path = tmp_path / "report.md"
    jsonl_path = tmp_path / "report.jsonl"

    write_baseline_reports(run, markdown_path=markdown_path, jsonl_path=jsonl_path)

    markdown = markdown_path.read_text(encoding="utf-8")
    assert "## Run provenance" in markdown
    assert "| Config | C0 (full_ddl, glossary=off, repair=off, cost_gate=off) |" in markdown
    assert "| Model | test-model |" in markdown
    assert "| Provider host | llm.example |" in markdown
    assert "| Max rows | 200 |" in markdown
    assert "## Execution metrics" in markdown
    assert load_results_jsonl(jsonl_path) == list(run.results)


def test_c3_config_label_and_report_provenance(tmp_path: Path) -> None:
    expected_label = "C3 (pruned, glossary=on, repair=on, cost_gate=on)"
    assert _config_label(C3_CONFIG) == expected_label
    run = BaselineRun(
        results=(),
        summary=BaselineSummary(
            total=0,
            strict_correct=0,
            lenient_correct=0,
            errors=0,
            valid_sql=0,
            strict_accuracy=None,
            lenient_accuracy=None,
            valid_sql_rate=None,
            mean_latency_ms=None,
            latency_p50_ms=None,
            latency_p95_ms=None,
        ),
        provenance=ReportProvenance(
            config=_config_label(C3_CONFIG),
            cases_file="eval/cases/test.yaml",
            split="dev",
            model="test-model",
            base_url_host="llm.example",
            schema_fingerprint="f" * 64,
            statement_timeout="3s",
            max_rows=200,
        ),
    )
    markdown_path = tmp_path / "c3.md"
    jsonl_path = tmp_path / "c3.jsonl"

    write_baseline_reports(run, markdown_path=markdown_path, jsonl_path=jsonl_path)

    markdown = markdown_path.read_text(encoding="utf-8")
    assert f"| Config | {expected_label} |" in markdown
    assert jsonl_path.exists()
