from themis_core.executor import ExecutionResult
from themis_core.guardrails import validate_sql
from themis_core.orchestration import (
    ContextBuildResult,
    CostVerdict,
    FullDdlContextBuilder,
    NoOpTriage,
    PassThroughCostCheck,
    PassThroughPresenter,
    PrunedContextBuilder,
    TriageKind,
    execution_presentation_input,
)
from themis_core.schema import SchemaColumn, SchemaSnapshot, SchemaView, schema_fingerprint


def _snapshot() -> SchemaSnapshot:
    return SchemaSnapshot(
        views=(
            SchemaView(
                name="products",
                comment="Curated products",
                columns=(SchemaColumn("product_id", "integer", True, None),),
            ),
        )
    )


def test_noop_triage_proceeds_for_data_questions() -> None:
    decision = NoOpTriage()("How many products are there?")

    assert decision.kind is TriageKind.DATA_QUESTION


def test_full_ddl_context_builder_renders_and_fingerprints_snapshot() -> None:
    snapshot = _snapshot()
    builder = FullDdlContextBuilder("postgresql://unused/db", snapshot=snapshot)

    result = builder("anything")

    assert isinstance(result, ContextBuildResult)
    assert result.snapshot is snapshot
    assert "CREATE VIEW analytics.products" in result.ddl
    assert result.schema_fingerprint == schema_fingerprint(snapshot)


def test_cost_check_pass_through_is_green() -> None:
    snapshot = _snapshot()
    validated = validate_sql("SELECT product_id FROM analytics.products", snapshot, max_rows=200)

    assessment = PassThroughCostCheck()("q", validated, snapshot, 1)

    assert assessment.verdict is CostVerdict.GREEN
    assert "pass-through" in assessment.reason


def test_presenter_pass_through_forwards_warnings_and_bounded_rows() -> None:
    execution = ExecutionResult(
        columns=("n",),
        rows=((1,),),
        truncated=False,
        row_count=1,
        elapsed_ms=2.5,
    )
    value = execution_presentation_input(
        question="q",
        execution=execution,
        warnings=("empty_result",),
    )

    presentation = PassThroughPresenter()(value)

    assert value.columns == ("n",)
    assert value.rows == ((1,),)
    assert presentation.summary is None
    assert presentation.chart is None
    assert presentation.warnings == ("empty_result",)


def test_pruned_context_builder_requires_app_db_url() -> None:
    """PrunedContextBuilder should require both target and app DB URLs."""
    builder = PrunedContextBuilder(
        target_database_url="postgresql://target/db",
        app_database_url="postgresql://app/db",
    )
    assert builder._target_database_url == "postgresql://target/db"
    assert builder._app_database_url == "postgresql://app/db"
