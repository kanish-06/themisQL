"""Semantic Metric Layer (M5).

Provides versioned YAML catalogs, Pydantic-validated loader, metric/entity resolver,
and AST conformance checker for glossary-driven SQL generation.
"""

from themis_core.semantic.conformance import (
    ConformanceCheck,
    ConformanceReport,
    ConformanceResult,
    check_conformance,
    conformance_to_failure,
)
from themis_core.semantic.linter import (
    LintIssue,
    LintReport,
    LintSeverity,
    SemanticLintError,
    lint_semantic,
)
from themis_core.semantic.loader import (
    SemanticLoadError,
    load_all,
    load_examples,
    load_glossary,
    load_tables,
)
from themis_core.semantic.models import (
    Ambiguity,
    Dimension,
    ExamplesBank,
    FewShotExample,
    GlobalRules,
    Glossary,
    MatchedEntity,
    MatchedMetric,
    Metric,
    MetricBindings,
    MetricExample,
    MetricRequires,
    TablesCatalog,
    TableView,
)
from themis_core.semantic.resolver import resolve_question

__all__ = [
    "Ambiguity",
    "ConformanceCheck",
    "ConformanceReport",
    "ConformanceResult",
    "Dimension",
    "ExamplesBank",
    "FewShotExample",
    "GlobalRules",
    # Models
    "Glossary",
    "LintIssue",
    "LintReport",
    "LintSeverity",
    "MatchedEntity",
    "MatchedMetric",
    "Metric",
    "MetricBindings",
    "MetricExample",
    "MetricRequires",
    "SemanticLintError",
    "SemanticLoadError",
    "TableView",
    "TablesCatalog",
    # Conformance
    "check_conformance",
    "conformance_to_failure",
    "lint_semantic",
    "load_all",
    "load_examples",
    # Loader
    "load_glossary",
    "load_tables",
    # Resolver
    "resolve_question",
]
