"""Unit tests for semantic catalog loader (M5)."""

from __future__ import annotations

import pytest
from themis_core.semantic.loader import (
    SemanticLoadError,
    load_all,
    load_examples,
    load_glossary,
    load_tables,
)


class TestLoadGlossary:
    def test_load_glossary_valid(self) -> None:
        glossary = load_glossary("semantic/glossary.yaml")
        assert glossary.version == 1
        assert len(glossary.metrics) == 7
        assert glossary.global_rules.timezone == "America/New_York"
        assert "is_test = false" in glossary.global_rules.default_exclusions

    def test_load_glossary_metric_ids_unique(self) -> None:
        glossary = load_glossary("semantic/glossary.yaml")
        ids = [m.id for m in glossary.metrics]
        assert len(ids) == len(set(ids))

    def test_load_glossary_metric_structure(self) -> None:
        glossary = load_glossary("semantic/glossary.yaml")
        net_rev = next(m for m in glossary.metrics if m.id == "net_revenue")
        assert net_rev.name == "Net Revenue"
        assert "revenue" in net_rev.synonyms
        assert net_rev.status == "certified"
        assert net_rev.owner == "finance"
        assert net_rev.grain == "order_item"
        assert "orders" in net_rev.requires.tables
        assert "order_items" in net_rev.requires.tables
        assert "orders.stat_cd IN ('C', 'S')" in net_rev.canonical_filters
        assert "orders.is_test = false" in net_rev.canonical_filters

    def test_load_glossary_dimensions(self) -> None:
        glossary = load_glossary("semantic/glossary.yaml")
        assert len(glossary.dimensions) == 6
        channel = next(d for d in glossary.dimensions if d.id == "channel")
        assert channel.column == "customers.acquisition_channel"
        assert channel.value_map is not None
        assert channel.value_map["E"] == "email"

    def test_load_glossary_missing_file_raises(self) -> None:
        with pytest.raises(SemanticLoadError, match="not found"):
            load_glossary("semantic/nonexistent.yaml")


class TestLoadTables:
    def test_load_tables_valid(self) -> None:
        tables = load_tables("semantic/tables.yaml")
        assert tables.version == 1
        assert len(tables.tables) == 10

    def test_load_tables_structure(self) -> None:
        tables = load_tables("semantic/tables.yaml")
        orders = next(t for t in tables.tables if t.name == "orders")
        assert orders.grain == "order"
        assert "order_id" in orders.join_keys
        assert "customer_id" in orders.join_keys
        assert orders.default_exclusions == [
            "orders.is_test = false",
            "orders.stat_cd IN ('C', 'S')",
        ]

    def test_load_tables_pii_columns(self) -> None:
        tables = load_tables("semantic/tables.yaml")
        customers = next(t for t in tables.tables if t.name == "customers")
        assert "email" in customers.pii_columns
        assert "name" in customers.pii_columns


class TestLoadExamples:
    def test_load_examples_valid(self) -> None:
        examples = load_examples("semantic/examples.yaml")
        assert examples.version == 1
        assert len(examples.examples) == 10

    def test_load_examples_disjoint_from_eval(self) -> None:
        """Verify examples.yaml is disjoint from eval/cases/ by ID prefix."""
        examples = load_examples("semantic/examples.yaml")
        for ex in examples.examples:
            assert ex.id.startswith("ex_"), f"Example ID {ex.id} must use ex_ prefix"

    def test_load_examples_matched_metrics(self) -> None:
        examples = load_examples("semantic/examples.yaml")
        ex = next(e for e in examples.examples if e.id == "ex_revenue_by_country")
        assert "revenue" in ex.matched_metrics
        assert "country" in ex.matched_entities


class TestLoadAll:
    def test_load_all_returns_tuple(self) -> None:
        glossary, tables, examples = load_all()
        assert glossary.version == 1
        assert tables.version == 1
        assert examples.version == 1
