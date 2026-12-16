"""Unit tests for metric/entity resolver with ambiguity detection (M5)."""

from __future__ import annotations

from themis_core.semantic.loader import load_all
from themis_core.semantic.models import ExamplesBank, Glossary, TablesCatalog
from themis_core.semantic.resolver import resolve_question


def _get_catalogs() -> tuple[Glossary, TablesCatalog, ExamplesBank]:
    return load_all()


class TestResolveMetrics:
    def test_resolve_net_revenue_exact(self) -> None:
        glossary, tables, examples = _get_catalogs()
        bindings = resolve_question(
            "What was net revenue last quarter?",
            glossary,
            tables,
            examples,
        )
        assert bindings.has_metrics()
        assert len(bindings.metrics) == 1
        assert bindings.metrics[0].metric.id == "net_revenue"
        assert bindings.metrics[0].match_type == "exact"

    def test_resolve_revenue_synonym(self) -> None:
        glossary, tables, examples = _get_catalogs()
        bindings = resolve_question(
            "What was total revenue last quarter?",
            glossary,
            tables,
            examples,
        )
        assert bindings.has_metrics()
        assert bindings.metrics[0].metric.id == "revenue"
        assert bindings.metrics[0].match_type == "synonym"

    def test_resolve_multiple_metrics(self) -> None:
        glossary, tables, examples = _get_catalogs()
        bindings = resolve_question(
            "Compare gross revenue and net revenue for last month",
            glossary,
            tables,
            examples,
        )
        assert len(bindings.metrics) == 2
        metric_ids = {m.metric.id for m in bindings.metrics}
        assert metric_ids == {"revenue", "net_revenue"}

    def test_resolve_active_customers(self) -> None:
        glossary, tables, examples = _get_catalogs()
        bindings = resolve_question(
            "How many active customers?",
            glossary,
            tables,
            examples,
        )
        assert bindings.has_metrics()
        assert bindings.metrics[0].metric.id == "active_customers"

    def test_resolve_aov(self) -> None:
        glossary, tables, examples = _get_catalogs()
        bindings = resolve_question(
            "What is average order value?",
            glossary,
            tables,
            examples,
        )
        assert bindings.has_metrics()
        assert bindings.metrics[0].metric.id == "aov"

    def test_resolve_refund_rate(self) -> None:
        glossary, tables, examples = _get_catalogs()
        bindings = resolve_question(
            "What is the refund rate?",
            glossary,
            tables,
            examples,
        )
        assert bindings.has_metrics()
        assert bindings.metrics[0].metric.id == "refund_rate"

    def test_resolve_delivered_orders(self) -> None:
        glossary, tables, examples = _get_catalogs()
        bindings = resolve_question(
            "How many delivered orders?",
            glossary,
            tables,
            examples,
        )
        assert bindings.has_metrics()
        assert bindings.metrics[0].metric.id == "delivered_orders"

    def test_resolve_active_subscriptions(self) -> None:
        glossary, tables, examples = _get_catalogs()
        bindings = resolve_question(
            "How many active subscriptions?",
            glossary,
            tables,
            examples,
        )
        assert bindings.has_metrics()
        assert bindings.metrics[0].metric.id == "active_subscriptions"


class TestResolveEntities:
    def test_resolve_table_entities(self) -> None:
        glossary, tables, examples = _get_catalogs()
        bindings = resolve_question(
            "Show me orders and customers",
            glossary,
            tables,
            examples,
        )
        table_entities = [e for e in bindings.entities if e.entity_type == "table"]
        assert len(table_entities) >= 2
        table_names = {e.canonical_name for e in table_entities}
        assert "orders" in table_names
        assert "customers" in table_names

    def test_resolve_dimension_entities(self) -> None:
        glossary, tables, examples = _get_catalogs()
        bindings = resolve_question(
            "Revenue by country and channel",
            glossary,
            tables,
            examples,
        )
        dim_entities = [e for e in bindings.entities if e.entity_type == "dimension"]
        dim_names = {e.canonical_name for e in dim_entities}
        assert "country" in dim_names
        assert "channel" in dim_names

    def test_resolve_channel_synonyms(self) -> None:
        glossary, tables, examples = _get_catalogs()
        bindings = resolve_question(
            "Revenue by paid social channel",
            glossary,
            tables,
            examples,
        )
        dim_entities = [e for e in bindings.entities if e.entity_type == "dimension"]
        dim_names = {e.canonical_name for e in dim_entities}
        assert "channel" in dim_names


class TestAmbiguityDetection:
    def test_ambiguity_revenue_vs_net_revenue(self) -> None:
        """Both 'revenue' and 'net_revenue' have 'revenue' as synonym - should detect ambiguity."""
        glossary, tables, examples = _get_catalogs()
        bindings = resolve_question(
            "What was revenue?",
            glossary,
            tables,
            examples,
        )
        # The term "revenue" matches both 'revenue' (synonym) and 'net_revenue' (synonym)
        # So we should get an ambiguity
        assert bindings.has_ambiguity()
        amb_terms = [a.term for a in bindings.ambiguities]
        assert "revenue" in amb_terms

    def test_ambiguity_detected_but_correct_metric_matched(self) -> None:
        """Even when 'revenue' term is ambiguous, 'net revenue' should match net_revenue metric."""
        glossary, tables, examples = _get_catalogs()
        bindings = resolve_question(
            "What was net revenue?",
            glossary,
            tables,
            examples,
        )
        # The term "revenue" is still ambiguous (matches both metrics)
        # But the correct metric (net_revenue) should be matched via "net_revenue" phrase
        assert bindings.has_ambiguity()
        assert len(bindings.metrics) == 1
        assert bindings.metrics[0].metric.id == "net_revenue"


class TestRequiredFiltersAndExclusions:
    def test_net_revenue_required_filters(self) -> None:
        glossary, tables, examples = _get_catalogs()
        bindings = resolve_question(
            "What was net revenue?",
            glossary,
            tables,
            examples,
        )
        assert "orders.stat_cd IN ('C', 'S')" in bindings.required_filters
        assert "orders.is_test = false" in bindings.required_filters

    def test_active_customers_has_both_exclusions(self) -> None:
        glossary, tables, examples = _get_catalogs()
        bindings = resolve_question(
            "How many active customers?",
            glossary,
            tables,
            examples,
        )
        assert "orders.stat_cd IN ('C', 'S')" in bindings.required_filters
        assert "orders.is_test = false" in bindings.required_filters
        assert "customers.is_test = false" in bindings.required_filters

    def test_default_exclusions_includes_is_test(self) -> None:
        glossary, tables, examples = _get_catalogs()
        bindings = resolve_question(
            "What was net revenue?",
            glossary,
            tables,
            examples,
        )
        # Should include default exclusions from global rules
        assert any("is_test = false" in de for de in bindings.default_exclusions)


class TestJoinGrain:
    def test_join_grain_order_item_for_net_revenue(self) -> None:
        glossary, tables, examples = _get_catalogs()
        bindings = resolve_question(
            "What was net revenue?",
            glossary,
            tables,
            examples,
        )
        assert bindings.join_grain == "order_item"

    def test_join_grain_customer_for_active_customers(self) -> None:
        glossary, tables, examples = _get_catalogs()
        bindings = resolve_question(
            "How many active customers?",
            glossary,
            tables,
            examples,
        )
        assert bindings.join_grain == "customer"


class TestFewShotSelection:
    def test_selects_relevant_examples(self) -> None:
        glossary, tables, examples = _get_catalogs()
        bindings = resolve_question(
            "What was net revenue by country last quarter?",
            glossary,
            tables,
            examples,
        )
        assert len(bindings.top_k_examples) > 0
        # Should select examples matching net_revenue and country
        {ex.id for ex in bindings.top_k_examples}
        assert any("net_revenue" in ex.matched_metrics for ex in bindings.top_k_examples)

    def test_top_k_limit(self) -> None:
        glossary, tables, examples = _get_catalogs()
        bindings = resolve_question(
            "What was net revenue?",
            glossary,
            tables,
            examples,
            top_k_examples=2,
        )
        assert len(bindings.top_k_examples) <= 2
