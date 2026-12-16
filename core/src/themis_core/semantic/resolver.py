"""Metric and entity resolver with structured ambiguity detection (M5).

Matches question terms/aliases to glossary metrics and tables.yaml entities.
Surfaces ambiguity when a term maps to multiple conflicting definitions.
Produces structured MetricBindings for prompt injection.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from difflib import get_close_matches
from typing import Literal

from themis_core.semantic.models import (
    Ambiguity,
    ExamplesBank,
    FewShotExample,
    Glossary,
    MatchedEntity,
    MatchedMetric,
    Metric,
    MetricBindings,
    TablesCatalog,
)


@dataclass(frozen=True, slots=True)
class _MatchCandidate:
    """Internal candidate during matching."""

    canonical_id: str
    display_name: str
    match_type: Literal["exact", "synonym", "fuzzy"]
    matched_term: str
    score: float


# Stop words to exclude from entity matching
STOP_WORDS = {
    "the",
    "and",
    "or",
    "but",
    "for",
    "nor",
    "yet",
    "so",
    "a",
    "an",
    "to",
    "of",
    "in",
    "on",
    "at",
    "by",
    "with",
    "from",
    "as",
    "is",
    "was",
    "were",
    "been",
    "be",
    "are",
    "what",
    "when",
    "where",
    "who",
    "why",
    "how",
    "which",
    "show",
    "me",
    "give",
    "get",
    "find",
    "list",
    "count",
    "sum",
    "average",
    "mean",
    "median",
    "max",
    "min",
    "last",
    "first",
    "this",
    "that",
    "these",
    "those",
    "my",
    "your",
    "our",
    "their",
    "his",
    "her",
    "its",
    "i",
    "you",
    "he",
    "she",
    "it",
    "we",
    "they",
    "them",
}


def _normalize_term(term: str) -> str:
    """Normalize a term for matching: lowercase, alphanumeric + underscore."""
    return re.sub(r"[^a-z0-9_]+", "_", term.lower()).strip("_")


def _is_stop_word(term: str) -> bool:
    """Check if a term is a stop word."""
    norm = _normalize_term(term)
    return norm in STOP_WORDS


def _tokenize_question(question: str) -> list[str]:
    """Extract meaningful tokens from a question."""
    # Split on non-alphanumeric, keep tokens >= 3 chars
    tokens = re.findall(r"[a-zA-Z][a-zA-Z0-9_]{2,}", question.lower())
    # Filter out stop words
    tokens = [t for t in tokens if not _is_stop_word(t)]
    # Also extract potential metric phrases (2-3 word combinations)
    words = [w for w in question.lower().split() if not _is_stop_word(w)]
    phrases = []
    for i in range(len(words) - 1):
        phrases.append(f"{words[i]}_{words[i + 1]}")
    for i in range(len(words) - 2):
        phrases.append(f"{words[i]}_{words[i + 1]}_{words[i + 2]}")
    return tokens + phrases


def _match_metrics(
    question: str,
    glossary: Glossary,
    *,
    fuzzy_threshold: float = 0.75,
) -> tuple[list[MatchedMetric], list[Ambiguity]]:
    """Match metrics from glossary to question terms."""
    tokens = _tokenize_question(question)
    matched: list[MatchedMetric] = []
    ambiguities: list[Ambiguity] = []
    seen_metric_ids: set[str] = set()

    # Build search index: term -> list of (metric, match_type)
    term_index: dict[str, list[tuple[Metric, str]]] = {}
    for metric in glossary.metrics:
        if metric.status == "deprecated":
            continue
        # Exact ID match
        term_index.setdefault(_normalize_term(metric.id), []).append((metric, "exact"))
        # Name match (if different from ID)
        name_norm = _normalize_term(metric.name)
        id_norm = _normalize_term(metric.id)
        if name_norm != id_norm:
            term_index.setdefault(name_norm, []).append((metric, "exact"))
        # Synonyms
        for syn in metric.synonyms:
            syn_norm = _normalize_term(syn)
            if syn_norm != id_norm and syn_norm != name_norm:
                term_index.setdefault(syn_norm, []).append((metric, "synonym"))

    # Check each token against index
    for token in tokens:
        norm_token = _normalize_term(token)
        if norm_token in term_index:
            candidates = term_index[norm_token]
            # Filter to certified metrics only, deduplicate by metric.id
            seen_ids: set[str] = set()
            certified: list[tuple[Metric, str]] = []
            for m, t in candidates:
                if m.status == "certified" and m.id not in seen_ids:
                    certified.append((m, t))
                    seen_ids.add(m.id)
            if not certified:
                continue
            if len(certified) == 1:
                metric, match_type = certified[0]
                if metric.id not in seen_metric_ids:
                    matched.append(
                        MatchedMetric(
                            metric=metric,
                            match_type=match_type,  # type: ignore[arg-type]
                            matched_term=token,
                        )
                    )
                    seen_metric_ids.add(metric.id)
            else:
                # Ambiguity: multiple certified metrics for same term
                candidate_ids = [m.id for m, _ in certified]
                reason = (
                    f"Term '{token}' matches multiple certified metrics: {', '.join(candidate_ids)}"
                )
                ambiguities.append(
                    Ambiguity(
                        term=token,
                        candidates=candidate_ids,
                        reason=reason,
                    )
                )

    # Fuzzy fallback for unmatched tokens (only if no exact matches found)
    if not matched:
        all_terms = list(term_index.keys())
        for token in tokens:
            norm_token = _normalize_term(token)
            close = get_close_matches(norm_token, all_terms, n=3, cutoff=fuzzy_threshold)
            if close:
                # Collect unique metrics from close matches
                fuzzy_metrics: dict[str, tuple[Metric, str]] = {}
                for ct in close:
                    for metric, match_type in term_index[ct]:
                        if metric.status == "certified" and metric.id not in fuzzy_metrics:
                            fuzzy_metrics[metric.id] = (metric, match_type)
                if len(fuzzy_metrics) == 1:
                    metric, match_type = next(iter(fuzzy_metrics.values()))
                    if metric.id not in seen_metric_ids:
                        matched.append(
                            MatchedMetric(
                                metric=metric,
                                match_type="fuzzy",
                                matched_term=token,
                            )
                        )
                        seen_metric_ids.add(metric.id)
                elif len(fuzzy_metrics) > 1:
                    candidate_ids = list(fuzzy_metrics.keys())
                    reason = (
                        f"Fuzzy term '{token}' matches multiple metrics: {', '.join(candidate_ids)}"
                    )
                    ambiguities.append(
                        Ambiguity(
                            term=token,
                            candidates=candidate_ids,
                            reason=reason,
                        )
                    )

    return matched, ambiguities


def _match_entities(
    question: str,
    tables_catalog: TablesCatalog,
    glossary: Glossary,
    *,
    fuzzy_threshold: float = 0.75,
) -> tuple[list[MatchedEntity], list[Ambiguity]]:
    """Match tables and dimensions from catalogs to question terms."""
    tokens = _tokenize_question(question)
    matched: list[MatchedEntity] = []
    ambiguities: list[Ambiguity] = []
    seen_entities: set[str] = set()

    # Build search index for tables - only exact name matches
    table_index: dict[str, list[tuple[str, str]]] = {}  # term -> [(canonical, match_type)]
    for table in tables_catalog.tables:
        table_index.setdefault(_normalize_term(table.name), []).append((table.name, "exact"))

    # Build search index for dimensions
    dim_index: dict[str, list[tuple[str, str]]] = {}
    for dim in glossary.dimensions:
        dim_index.setdefault(_normalize_term(dim.id), []).append((dim.id, "exact"))
        # Column name
        col_name = dim.column.split(".")[-1]
        dim_index.setdefault(_normalize_term(col_name), []).append((dim.id, "exact"))
        # Value map keys
        if dim.value_map:
            for key, val in dim.value_map.items():
                dim_index.setdefault(_normalize_term(key), []).append((dim.id, "synonym"))
                dim_index.setdefault(_normalize_term(val), []).append((dim.id, "synonym"))

    # Check tokens for exact matches first
    for token in tokens:
        norm_token = _normalize_term(token)

        # Tables - exact match only
        if norm_token in table_index:
            candidates = table_index[norm_token]
            unique_tables = list({c[0] for c in candidates})
            if len(unique_tables) == 1:
                canonical = unique_tables[0]
                match_type = next(t for c, t in candidates if c == canonical)
                if canonical not in seen_entities:
                    matched.append(
                        MatchedEntity(
                            entity_type="table",
                            name=canonical,
                            canonical_name=canonical,
                            match_type=match_type,  # type: ignore[arg-type]
                            matched_term=token,
                        )
                    )
                    seen_entities.add(canonical)
            else:
                reason = f"Term '{token}' matches multiple tables: {', '.join(unique_tables)}"
                ambiguities.append(
                    Ambiguity(
                        term=token,
                        candidates=unique_tables,
                        reason=reason,
                    )
                )

        # Dimensions
        if norm_token in dim_index:
            candidates = dim_index[norm_token]
            unique_dims = list({c[0] for c in candidates})
            if len(unique_dims) == 1:
                canonical = unique_dims[0]
                match_type = next(t for c, t in candidates if c == canonical)
                if canonical not in seen_entities:
                    matched.append(
                        MatchedEntity(
                            entity_type="dimension",
                            name=canonical,
                            canonical_name=canonical,
                            match_type=match_type,  # type: ignore[arg-type]
                            matched_term=token,
                        )
                    )
                    seen_entities.add(canonical)
            else:
                reason = f"Term '{token}' matches multiple dimensions: {', '.join(unique_dims)}"
                ambiguities.append(
                    Ambiguity(
                        term=token,
                        candidates=unique_dims,
                        reason=reason,
                    )
                )

    # Fuzzy fallback for tables (match against table names only)
    if not any(e.entity_type == "table" for e in matched):
        all_table_names = [t.name for t in tables_catalog.tables]
        for token in tokens:
            norm_token = _normalize_term(token)
            close = get_close_matches(norm_token, all_table_names, n=3, cutoff=fuzzy_threshold)
            if close:
                unique_tables = list(set(close))
                if len(unique_tables) == 1:
                    canonical = unique_tables[0]
                    if canonical not in seen_entities:
                        matched.append(
                            MatchedEntity(
                                entity_type="table",
                                name=canonical,
                                canonical_name=canonical,
                                match_type="fuzzy",
                                matched_term=token,
                            )
                        )
                        seen_entities.add(canonical)
                else:
                    reason = (
                        f"Fuzzy term '{token}' matches multiple tables: {', '.join(unique_tables)}"
                    )
                    ambiguities.append(
                        Ambiguity(
                            term=token,
                            candidates=unique_tables,
                            reason=reason,
                        )
                    )

    # Fuzzy fallback for dimensions
    if not any(e.entity_type == "dimension" for e in matched):
        all_dim_terms = list(dim_index.keys())
        for token in tokens:
            norm_token = _normalize_term(token)
            close = get_close_matches(norm_token, all_dim_terms, n=3, cutoff=fuzzy_threshold)
            if close:
                fuzzy_entities: dict[str, str] = {}
                for ct in close:
                    for canonical, match_type in dim_index[ct]:
                        if canonical not in fuzzy_entities:
                            fuzzy_entities[canonical] = match_type
                if len(fuzzy_entities) == 1:
                    canonical, match_type = next(iter(fuzzy_entities.items()))
                    if canonical not in seen_entities:
                        matched.append(
                            MatchedEntity(
                                entity_type="dimension",
                                name=canonical,
                                canonical_name=canonical,
                                match_type="fuzzy",
                                matched_term=token,
                            )
                        )
                        seen_entities.add(canonical)
                elif len(fuzzy_entities) > 1:
                    candidate_ids = list(fuzzy_entities.keys())
                    reason = (
                        f"Fuzzy term '{token}' matches multiple dimensions: "
                        f"{', '.join(candidate_ids)}"
                    )
                    ambiguities.append(
                        Ambiguity(
                            term=token,
                            candidates=candidate_ids,
                            reason=reason,
                        )
                    )

    return matched, ambiguities


def _select_top_k_examples(
    question: str,
    matched_metrics: list[MatchedMetric],
    examples_bank: ExamplesBank,
    k: int = 3,
) -> list[FewShotExample]:
    """Select top-k few-shot examples relevant to matched metrics."""
    if not examples_bank.examples:
        return []

    metric_ids = {m.metric.id for m in matched_metrics}

    # Score examples by metric overlap
    scored: list[tuple[float, FewShotExample]] = []
    for ex in examples_bank.examples:
        overlap = len(set(ex.matched_metrics) & metric_ids)
        # Also consider token overlap with question
        q_tokens = set(_tokenize_question(question))
        ex_tokens = set(_tokenize_question(ex.question))
        token_overlap = len(q_tokens & ex_tokens)
        score = overlap * 10 + token_overlap
        if score > 0:
            scored.append((score, ex))

    # Sort by score descending, take top k
    scored.sort(key=lambda x: x[0], reverse=True)
    return [ex for _, ex in scored[:k]]


def _collect_bindings(
    matched_metrics: list[MatchedMetric],
) -> tuple[tuple[str, ...], tuple[str, ...], str | None]:
    """Collect required filters, default exclusions, and join grain from matched metrics."""
    required_filters: set[str] = set()
    default_exclusions: set[str] = set()
    grains: set[str] = set()

    for mm in matched_metrics:
        metric = mm.metric
        required_filters.update(metric.canonical_filters)
        # Global default exclusions from glossary
        for excl in metric.requires.tables:
            table_excl = f"{excl}.is_test = false"
            default_exclusions.add(table_excl)
        grains.add(metric.grain)

    # Determine join grain (finest grain wins)
    grain_priority = {
        "refund": 0,
        "order_item": 1,
        "order": 2,
        "subscription": 3,
        "customer": 4,
        "product": 5,
        "category": 6,
        "plan": 7,
    }
    join_grain = None
    if grains:
        join_grain = min(grains, key=lambda g: grain_priority.get(g, 99))

    return (
        tuple(sorted(required_filters)),
        tuple(sorted(default_exclusions)),
        join_grain,
    )


def resolve_question(
    question: str,
    glossary: Glossary,
    tables_catalog: TablesCatalog,
    examples_bank: ExamplesBank,
    *,
    top_k_examples: int = 3,
    fuzzy_threshold: float = 0.75,
) -> MetricBindings:
    """Resolve a question to metric bindings with ambiguity detection."""

    matched_metrics, metric_ambiguities = _match_metrics(
        question, glossary, fuzzy_threshold=fuzzy_threshold
    )
    matched_entities, entity_ambiguities = _match_entities(
        question, tables_catalog, glossary, fuzzy_threshold=fuzzy_threshold
    )
    all_ambiguities = metric_ambiguities + entity_ambiguities

    top_examples = _select_top_k_examples(
        question, matched_metrics, examples_bank, k=top_k_examples
    )

    required_filters, default_exclusions, join_grain = _collect_bindings(matched_metrics)

    return MetricBindings(
        metrics=tuple(matched_metrics),
        entities=tuple(matched_entities),
        ambiguities=tuple(all_ambiguities),
        required_filters=required_filters,
        default_exclusions=default_exclusions,
        join_grain=join_grain,
        top_k_examples=tuple(top_examples),
    )
