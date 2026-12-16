"""Pydantic models for the semantic metric layer (M5).

Versioned YAML catalogs: glossary.yaml, tables.yaml, examples.yaml.
All models are frozen and validated on load.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Annotated, Literal

from pydantic import BaseModel, Field, field_validator


class MetricStatus(str):
    """Lifecycle status of a metric definition."""

    CERTIFIED = "certified"
    DRAFT = "draft"
    DEPRECATED = "deprecated"


class Metric(BaseModel):
    """Canonical business metric definition."""

    model_config = {"frozen": True, "extra": "forbid"}

    id: Annotated[str, Field(pattern=r"^[a-z][a-z0-9_]*$")]
    name: str
    synonyms: list[str] = Field(default_factory=list)
    status: Literal["certified", "draft", "deprecated"] = "certified"
    owner: str
    description: str
    grain: str
    expression: str
    requires: MetricRequires
    canonical_filters: list[str] = Field(default_factory=list)
    time_column: str | None = None
    allowed_dimensions: list[str] = Field(default_factory=list)
    caveats: str | None = None
    ambiguity: str | None = None
    examples: list[MetricExample] = Field(default_factory=list)

    @field_validator("synonyms", "canonical_filters", "allowed_dimensions", mode="before")
    @classmethod
    def _ensure_list(cls, v: list[str] | None) -> list[str]:
        if v is None:
            return []
        return v


class MetricRequires(BaseModel):
    """Tables and joins required for a metric."""

    model_config = {"frozen": True, "extra": "forbid"}

    tables: list[str]
    joins: list[str] = Field(default_factory=list)


class MetricExample(BaseModel):
    """Few-shot example for a specific metric."""

    model_config = {"frozen": True, "extra": "forbid"}

    question: str
    sql: str


class Dimension(BaseModel):
    """Dimension definition (shared across metrics)."""

    model_config = {"frozen": True, "extra": "forbid"}

    id: Annotated[str, Field(pattern=r"^[a-z][a-z0-9_]*$")]
    column: str
    value_map: dict[str, str] | None = None


class GlobalRules(BaseModel):
    """Global glossary rules applied to all metrics."""

    model_config = {"frozen": True, "extra": "forbid"}

    timezone: str = "America/New_York"
    fiscal_year_start_month: int = 1
    phrases: dict[str, str] = Field(default_factory=dict)
    default_exclusions: list[str] = Field(default_factory=list)


class Glossary(BaseModel):
    """Top-level glossary catalog."""

    model_config = {"frozen": True, "extra": "forbid"}

    version: int
    global_rules: GlobalRules = Field(default_factory=GlobalRules)
    metrics: list[Metric]
    dimensions: list[Dimension] = Field(default_factory=list)


class TableView(BaseModel):
    """Curated analytics view semantics."""

    model_config = {"frozen": True, "extra": "forbid"}

    name: str
    description: str
    grain: str
    columns: list[str] = Field(default_factory=list)
    join_keys: list[str] = Field(default_factory=list)
    business_description: str | None = None
    pii_columns: list[str] = Field(default_factory=list)
    default_exclusions: list[str] = Field(default_factory=list)


class TablesCatalog(BaseModel):
    """Top-level tables catalog."""

    model_config = {"frozen": True, "extra": "forbid"}

    version: int
    tables: list[TableView]


class FewShotExample(BaseModel):
    """Curated NL-to-SQL few-shot example (disjoint from eval/cases)."""

    model_config = {"frozen": True, "extra": "forbid"}

    id: str
    question: str
    sql: str
    matched_metrics: list[str] = Field(default_factory=list)
    matched_entities: list[str] = Field(default_factory=list)
    tags: list[str] = Field(default_factory=list)
    difficulty: Literal["easy", "medium", "hard"] = "medium"


class ExamplesBank(BaseModel):
    """Top-level few-shot examples bank."""

    model_config = {"frozen": True, "extra": "forbid"}

    version: int
    examples: list[FewShotExample]


# Resolution result models
@dataclass(frozen=True, slots=True)
class MatchedMetric:
    """A metric matched to the question."""

    metric: Metric
    match_type: Literal["exact", "synonym", "fuzzy"]
    matched_term: str


@dataclass(frozen=True, slots=True)
class MatchedEntity:
    """An entity (table/view/dimension) matched to the question."""

    entity_type: Literal["table", "dimension"]
    name: str
    canonical_name: str
    match_type: Literal["exact", "synonym", "fuzzy"]
    matched_term: str


@dataclass(frozen=True, slots=True)
class Ambiguity:
    """Ambiguity detected during resolution."""

    term: str
    candidates: list[str]
    reason: str


@dataclass(frozen=True, slots=True)
class MetricBindings:
    """Structured metric bindings for prompt injection."""

    metrics: tuple[MatchedMetric, ...]
    entities: tuple[MatchedEntity, ...]
    ambiguities: tuple[Ambiguity, ...]
    required_filters: tuple[str, ...]
    default_exclusions: tuple[str, ...]
    join_grain: str | None
    top_k_examples: tuple[FewShotExample, ...]

    def has_ambiguity(self) -> bool:
        return len(self.ambiguities) > 0

    def has_metrics(self) -> bool:
        return len(self.metrics) > 0


# Forward references
Metric.model_rebuild()
Glossary.model_rebuild()
TablesCatalog.model_rebuild()
ExamplesBank.model_rebuild()
