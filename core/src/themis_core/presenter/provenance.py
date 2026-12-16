"""Provenance and JSON-safe payload helpers for presenter output."""

from __future__ import annotations

import datetime as dt
from decimal import Decimal
from typing import Any

from themis_core.config import PipelineConfig, SchemaMode
from themis_core.semantic.models import MetricBindings


def jsonable_cell(value: Any) -> Any:
    """Encode cells with the same stable conventions as the API contract."""

    if isinstance(value, Decimal):
        return format(value, "f")
    if isinstance(value, (dt.datetime, dt.date, dt.time)):
        return value.isoformat()
    if isinstance(value, (bytes, bytearray, memoryview)):
        return bytes(value).hex()
    return value


def jsonable_rows(rows: tuple[tuple[Any, ...], ...] | list[list[Any]]) -> list[list[Any]]:
    """Convert result rows into JSON-safe lists."""

    return [[jsonable_cell(value) for value in row] for row in rows]


def metric_bindings_to_dict(bindings: MetricBindings | None) -> dict[str, Any] | None:
    """Serialize resolved glossary bindings for the provenance drawer and audit."""

    if bindings is None:
        return None
    return {
        "metrics": [
            {
                "id": matched.metric.id,
                "name": matched.metric.name,
                "match_type": matched.match_type,
                "matched_term": matched.matched_term,
                "status": matched.metric.status,
                "description": matched.metric.description,
                "grain": matched.metric.grain,
                "expression": matched.metric.expression,
                "canonical_filters": list(matched.metric.canonical_filters),
                "allowed_dimensions": list(matched.metric.allowed_dimensions),
                "caveats": matched.metric.caveats,
            }
            for matched in bindings.metrics
        ],
        "entities": [
            {
                "entity_type": entity.entity_type,
                "name": entity.name,
                "canonical_name": entity.canonical_name,
                "match_type": entity.match_type,
                "matched_term": entity.matched_term,
            }
            for entity in bindings.entities
        ],
        "ambiguities": [
            {
                "term": ambiguity.term,
                "candidates": list(ambiguity.candidates),
                "reason": ambiguity.reason,
            }
            for ambiguity in bindings.ambiguities
        ],
        "required_filters": list(bindings.required_filters),
        "default_exclusions": list(bindings.default_exclusions),
        "join_grain": bindings.join_grain,
        "top_k_examples": [
            {
                "id": example.id,
                "question": example.question,
                "sql": example.sql,
                "matched_metrics": list(example.matched_metrics),
                "matched_entities": list(example.matched_entities),
                "tags": list(example.tags),
                "difficulty": example.difficulty,
            }
            for example in bindings.top_k_examples
        ],
    }


def build_clarification(
    *,
    error: str | None,
    assumptions: tuple[str, ...],
    metric_bindings: dict[str, Any] | None,
) -> dict[str, Any]:
    """Build actionable clarification options from ambiguity and assumption metadata."""

    options: list[dict[str, str]] = []
    seen: set[str] = set()
    ambiguities = (metric_bindings or {}).get("ambiguities", [])
    if isinstance(ambiguities, list):
        for ambiguity in ambiguities:
            if not isinstance(ambiguity, dict):
                continue
            candidates = ambiguity.get("candidates", [])
            if not isinstance(candidates, list):
                continue
            for candidate in candidates:
                text = str(candidate)
                if text and text not in seen:
                    seen.add(text)
                    options.append({"label": text.replace("_", " "), "value": text})

    message = error or (assumptions[0] if assumptions else "")
    if not message:
        message = "Please clarify what you would like to measure or filter before I generate SQL."
    return {"message": message, "options": options}


def config_label(config: PipelineConfig) -> str:
    """Return the benchmark/preset label shown in provenance."""

    return config_label_from_flags(
        schema_mode=config.schema_mode,
        glossary=config.glossary,
        repair=config.repair,
        cost_gate=config.cost_gate,
    )


def config_label_from_dict(config: dict[str, Any]) -> str:
    """Return a preset label from the persisted audit request config dictionary."""

    raw_mode = config.get("schema_mode", SchemaMode.FULL_DDL.value)
    try:
        schema_mode = SchemaMode(str(raw_mode))
    except ValueError:
        schema_mode = SchemaMode.FULL_DDL
    return config_label_from_flags(
        schema_mode=schema_mode,
        glossary=bool(config.get("glossary", False)),
        repair=bool(config.get("repair", False)),
        cost_gate=bool(config.get("cost_gate", False)),
    )


def config_label_from_flags(
    *,
    schema_mode: SchemaMode,
    glossary: bool,
    repair: bool,
    cost_gate: bool,
) -> str:
    """Map pipeline flags to the familiar C0-C3 preset labels."""

    if schema_mode is SchemaMode.FULL_DDL and not glossary and not cost_gate:
        return "C0_REPAIR" if repair else "C0"
    if schema_mode is SchemaMode.PRUNED:
        if not glossary and not repair and not cost_gate:
            return "C1"
        if glossary and not repair and not cost_gate:
            return "C2"
        if glossary and repair and cost_gate:
            return "C3"
    return "CUSTOM"


def build_answer_payload(
    *,
    request_id: str,
    question: str,
    status: str,
    terminal_state: str,
    sql: str | None,
    validated_sql: str | None,
    tables_used: tuple[str, ...],
    assumptions: tuple[str, ...],
    columns: tuple[str, ...],
    rows: tuple[tuple[Any, ...], ...],
    row_count: int,
    truncated: bool,
    total_latency_ms: float,
    llm_latency_ms: float,
    execution_latency_ms: float | None,
    warnings: tuple[str, ...],
    error: str | None,
    error_code: str | None,
    summary: str | None,
    grounding: dict[str, Any] | None,
    metric_bindings: dict[str, Any] | None,
    explain_summary: dict[str, Any] | None,
    attempts_used: int,
    config: PipelineConfig,
    clarification: dict[str, Any] | None,
) -> dict[str, Any]:
    """Assemble the persisted/answer-ready payload from first-class result fields."""

    return {
        "request_id": request_id,
        "audit_id": request_id or None,
        "replay_endpoint": f"/ask/{request_id}/replay" if request_id else None,
        "question": question,
        "status": status,
        "terminal_state": terminal_state,
        "sql": sql,
        "validated_sql": validated_sql,
        "tables_used": list(tables_used),
        "assumptions": list(assumptions),
        "columns": list(columns),
        "rows": jsonable_rows(rows),
        "row_count": row_count,
        "truncated": truncated,
        "latency_ms": total_latency_ms,
        "llm_latency_ms": llm_latency_ms,
        "execution_latency_ms": execution_latency_ms,
        "warnings": list(warnings),
        "error": error,
        "error_code": error_code,
        "summary": summary,
        "grounding": grounding,
        "metric_bindings": metric_bindings,
        "explain_summary": explain_summary,
        "attempts_used": attempts_used,
        "config_label": config_label(config),
        "clarification": clarification,
    }
