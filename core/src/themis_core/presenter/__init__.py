"""Deterministic presenter grounding for themisQL answers."""

from themis_core.presenter.grounded import GroundedPresenter
from themis_core.presenter.grounding import build_summary, verify_grounding
from themis_core.presenter.models import GroundingIssue, GroundingReport
from themis_core.presenter.provenance import (
    build_answer_payload,
    build_clarification,
    config_label,
    config_label_from_dict,
    jsonable_cell,
    jsonable_rows,
    metric_bindings_to_dict,
)

__all__ = [
    "GroundedPresenter",
    "GroundingIssue",
    "GroundingReport",
    "build_answer_payload",
    "build_clarification",
    "build_summary",
    "config_label",
    "config_label_from_dict",
    "jsonable_cell",
    "jsonable_rows",
    "metric_bindings_to_dict",
    "verify_grounding",
]
