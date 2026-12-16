"""Unit tests for deterministic presenter grounding and provenance payloads."""

from __future__ import annotations

from decimal import Decimal

import pytest
from themis_core.config import C0_CONFIG
from themis_core.orchestration.stages import PresentationInput
from themis_core.presenter import (
    GroundedPresenter,
    build_answer_payload,
    build_clarification,
    metric_bindings_to_dict,
    verify_grounding,
)
from themis_core.semantic.models import (
    Ambiguity,
    MatchedMetric,
    Metric,
    MetricBindings,
    MetricRequires,
)


def test_grounded_summary_is_built_from_rows_and_passes_verification() -> None:
    presenter = GroundedPresenter()
    presentation = presenter(
        PresentationInput(
            question="How many products are there?",
            columns=("product_count", "total_revenue"),
            rows=((42, Decimal("1234.50")),),
            truncated=False,
            row_count=1,
        )
    )

    assert presentation.summary == (
        "The query returned 1 row: `product_count` = 42; `total_revenue` = 1234.50."
    )
    assert presentation.warnings == ()
    assert presentation.grounding is not None
    assert presentation.grounding["passed"] is True
    assert presentation.grounding["numbers_checked"] == 3
    assert presentation.grounding["entities_checked"] == 2


def test_verify_grounding_normalizes_formats_and_standard_rounding() -> None:
    rows = ((Decimal("1234.56"), Decimal("0.125"), 42, "2024-01-02", "12,345"),)
    summary = (
        "Revenue was $1,234.56, rate was 12.5%, total 42, date 2024-01-02, "
        "comma 12,345 and rounded $1,234.6 and 0.13 and 1235."
    )

    report = verify_grounding(
        summary,
        ("revenue", "rate", "total", "day", "raw"),
        rows,
        row_count=1,
    )

    assert report.passed is True
    assert report.summary_retained is True
    assert report.issues == ()


def test_verify_grounding_catches_ungrounded_numbers_and_entities() -> None:
    summary = "Revenue was $9,999.99 for `fake_metric` and 999 rows across `revenue`."

    report = verify_grounding(
        summary,
        ("revenue",),
        ((Decimal("1234.56"),),),
        row_count=1,
    )

    assert report.passed is False
    assert report.summary_retained is False
    kinds = {issue.kind for issue in report.issues}
    claims = {issue.claim for issue in report.issues}
    assert kinds == {"ungrounded_number", "ungrounded_entity"}
    assert "999" in claims
    assert "fake_metric" in claims


def test_grounded_presenter_drops_tampered_summary_with_structured_warning(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import themis_core.presenter.grounded as grounded_module

    monkeypatch.setattr(
        grounded_module,
        "build_summary",
        lambda *args, **kwargs: "The query returned 999 ungrounded rows.",
    )
    presenter = GroundedPresenter()

    presentation = presenter(
        PresentationInput(
            question="How many products?",
            columns=("count",),
            rows=((1,),),
            truncated=False,
            row_count=1,
        )
    )

    assert presentation.summary is None
    assert "summary_grounding_failed" in presentation.warnings
    assert presentation.grounding is not None
    assert presentation.grounding["passed"] is False
    assert presentation.grounding["summary_retained"] is False
    assert presentation.grounding["issues"][0]["kind"] == "ungrounded_number"


def test_provenance_payload_matches_presenter_output_and_bilingual_bindings() -> None:
    metric = Metric(
        id="gross_revenue",
        name="Gross Revenue",
        owner="finance",
        description="Revenue before returns",
        grain="order",
        expression="SUM(orders.amount)",
        requires=MetricRequires(tables=["orders"]),
        canonical_filters=["orders.status = 'completed'"],
        allowed_dimensions=["orders.created_at"],
        caveats="Excludes cancelled orders",
    )
    bindings = MetricBindings(
        metrics=(MatchedMetric(metric=metric, match_type="exact", matched_term="revenue"),),
        entities=(),
        ambiguities=(
            Ambiguity(
                term="revenue",
                candidates=["gross_revenue", "net_revenue"],
                reason="multiple revenue metrics match",
            ),
        ),
        required_filters=("orders.status = 'completed'",),
        default_exclusions=("cancelled orders",),
        join_grain="order",
        top_k_examples=(),
    )
    bindings_payload = metric_bindings_to_dict(bindings)
    payload = build_answer_payload(
        request_id="00000000-0000-0000-0000-000000000777",
        question="What is revenue?",
        status="answered",
        terminal_state="done",
        sql="SELECT SUM(amount) FROM analytics.orders",
        validated_sql="SELECT SUM(amount) FROM analytics.orders LIMIT 200",
        tables_used=("analytics.orders",),
        assumptions=("gross revenue uses completed orders",),
        columns=("gross_revenue",),
        rows=((Decimal("1234.50"),),),
        row_count=1,
        truncated=False,
        total_latency_ms=15.0,
        llm_latency_ms=10.0,
        execution_latency_ms=3.0,
        warnings=(),
        error=None,
        error_code=None,
        summary="The query returned 1 row: `gross_revenue` = 1234.50.",
        grounding={"passed": True, "summary_retained": True},
        metric_bindings=bindings_payload,
        explain_summary={"total_cost": 1.2, "risk": "green"},
        attempts_used=1,
        config=C0_CONFIG,
        clarification=None,
    )

    assert payload["request_id"] == "00000000-0000-0000-0000-000000000777"
    assert payload["audit_id"] == payload["request_id"]
    assert payload["replay_endpoint"] == "/ask/00000000-0000-0000-0000-000000000777/replay"
    assert payload["validated_sql"] == "SELECT SUM(amount) FROM analytics.orders LIMIT 200"
    assert payload["tables_used"] == ["analytics.orders"]
    assert payload["assumptions"] == ["gross revenue uses completed orders"]
    assert payload["rows"] == [["1234.50"]]
    assert payload["metric_bindings"]["metrics"][0]["id"] == "gross_revenue"
    assert payload["metric_bindings"]["ambiguities"][0]["candidates"] == [
        "gross_revenue",
        "net_revenue",
    ]
    assert payload["explain_summary"] == {"total_cost": 1.2, "risk": "green"}
    assert payload["attempts_used"] == 1
    assert payload["summary"] == "The query returned 1 row: `gross_revenue` = 1234.50."
    assert payload["grounding"] == {"passed": True, "summary_retained": True}

    clarification = build_clarification(
        error=None,
        assumptions=(),
        metric_bindings=bindings_payload,
    )
    assert [option["value"] for option in clarification["options"]] == [
        "gross_revenue",
        "net_revenue",
    ]


def test_grounding_handles_empty_and_truncated_results() -> None:
    empty = verify_grounding("The query returned no rows.", (), (), row_count=0)
    truncated_presentation = GroundedPresenter()(
        PresentationInput(
            question="List products",
            columns=("product_id",),
            rows=((1,), (2,)),
            truncated=True,
            row_count=200,
        )
    )

    assert empty.passed is True
    assert truncated_presentation.summary is not None
    assert "200 rows" in truncated_presentation.summary
    assert "(truncated)" in truncated_presentation.summary
    assert truncated_presentation.grounding is not None
    assert truncated_presentation.grounding["passed"] is True
