"""Deterministic grounded presenter stage hook."""

from __future__ import annotations

from themis_core.orchestration.stages import Presentation, PresentationInput
from themis_core.presenter.grounding import build_summary, verify_grounding
from themis_core.presenter.models import GroundingIssue, GroundingReport


class GroundedPresenter:
    """Generate a summary from rows, verify it, and degrade safely on failure.

    The candidate summary is rendered from the bounded result itself and then
    checked by :func:`verify_grounding`. If any numeric or entity claim cannot be
    grounded, the summary is dropped, a stable ``summary_grounding_failed``
    warning is appended, and the structured grounding report explains why.
    """

    def __call__(self, value: PresentationInput) -> Presentation:
        warnings = list(value.warnings)
        try:
            candidate = build_summary(
                value.columns,
                value.rows,
                row_count=value.row_count,
                truncated=value.truncated,
            )
            report = verify_grounding(
                candidate,
                value.columns,
                value.rows,
                row_count=value.row_count,
            )
        except Exception as exc:  # pragma: no cover - defensive fallback
            candidate = None
            report = GroundingReport(
                checked=True,
                passed=False,
                summary_retained=False,
                issues=(
                    GroundingIssue(
                        kind="presenter_error",
                        claim="summary",
                        message=f"presenter failed safely: {type(exc).__name__}",
                    ),
                ),
                reason="presenter error; degraded to table-only",
            )

        if not report.passed or not candidate:
            candidate = None
            warnings.append("summary_grounding_failed")
        warnings = list(dict.fromkeys(warnings))
        grounding = report.to_dict()
        return Presentation(
            summary=candidate,
            warnings=tuple(warnings),
            grounding=grounding,
            payload={"summary_retained": report.passed, "grounding": grounding},
        )
