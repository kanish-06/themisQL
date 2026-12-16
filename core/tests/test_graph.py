"""Tests for FK/join graph expansion (M4)."""

from __future__ import annotations

from themis_core.index.graph import (
    build_join_graph,
    expand_with_bridge_tables,
    find_shortest_join_path,
    get_join_hints,
)
from themis_core.index.schema import JoinEdge, SchemaIndexSnapshot


class TestBuildJoinGraph:
    """Tests for building the join graph adjacency list."""

    def test_build_graph_from_edges(self) -> None:
        edges = (
            JoinEdge("orders", "customer_id", "customers", "customer_id"),
            JoinEdge("order_items", "order_id", "orders", "order_id"),
        )
        graph = build_join_graph(
            SchemaIndexSnapshot(
                schema_fingerprint="test",
                tables=(),
                columns=(),
                join_edges=edges,
                metadata={},
            )
        )
        assert "orders" in graph
        assert "customers" in graph
        assert "order_items" in graph

    def test_graph_has_reverse_edges(self) -> None:
        edges = (JoinEdge("orders", "customer_id", "customers", "customer_id"),)
        graph = build_join_graph(
            SchemaIndexSnapshot(
                schema_fingerprint="test",
                tables=(),
                columns=(),
                join_edges=edges,
                metadata={},
            )
        )
        # Should have reverse edge: customers -> orders
        customer_edges = graph.get("customers", [])
        assert any(e.to_table == "orders" for e in customer_edges)


class TestFindShortestJoinPath:
    """Tests for BFS shortest path finding."""

    def test_same_table_returns_trivial_path(self) -> None:

        graph: dict[str, list[JoinEdge]] = {"orders": []}
        path = find_shortest_join_path(graph, "orders", "orders")
        assert path is not None
        assert path.tables == ("orders",)
        assert path.edges == ()
        assert path.total_confidence == 1.0

    def test_direct_edge_found(self) -> None:
        edges = (JoinEdge("orders", "customer_id", "customers", "customer_id"),)
        graph = build_join_graph(
            SchemaIndexSnapshot(
                schema_fingerprint="test",
                tables=(),
                columns=(),
                join_edges=edges,
                metadata={},
            )
        )
        path = find_shortest_join_path(graph, "orders", "customers")
        assert path is not None
        assert path.tables == ("orders", "customers")
        assert len(path.edges) == 1
        assert path.edges[0].from_table == "orders"

    def test_bridge_table_found(self) -> None:
        # orders -> order_items -> products
        edges = (
            JoinEdge("orders", "order_id", "order_items", "order_id"),
            JoinEdge("order_items", "product_id", "products", "product_id"),
        )
        graph = build_join_graph(
            SchemaIndexSnapshot(
                schema_fingerprint="test",
                tables=(),
                columns=(),
                join_edges=edges,
                metadata={},
            )
        )
        path = find_shortest_join_path(graph, "orders", "products")
        assert path is not None
        assert path.tables == ("orders", "order_items", "products")
        assert len(path.edges) == 2

    def test_no_path_returns_none(self) -> None:

        graph: dict[str, list[JoinEdge]] = {"orders": [], "products": []}
        path = find_shortest_join_path(graph, "orders", "products")
        assert path is None

    def test_max_hops_limit(self) -> None:
        # Chain of 5 tables = 4 edges/hops
        edges = (
            JoinEdge("a", "id", "b", "id"),
            JoinEdge("b", "id", "c", "id"),
            JoinEdge("c", "id", "d", "id"),
            JoinEdge("d", "id", "e", "id"),
        )
        graph = build_join_graph(
            SchemaIndexSnapshot(
                schema_fingerprint="test",
                tables=(),
                columns=(),
                join_edges=edges,
                metadata={},
            )
        )
        # max_hops=3 means max 3 edges = 4 tables, but we need 4 edges = 5 tables
        path = find_shortest_join_path(graph, "a", "e", max_hops=3)
        assert path is None  # Needs 4 hops, limit is 3

        path = find_shortest_join_path(graph, "a", "e", max_hops=4)
        assert path is not None


class TestExpandWithBridgeTables:
    """Tests for bridge table expansion."""

    def test_single_table_no_expansion(self) -> None:
        edges = (JoinEdge("orders", "customer_id", "customers", "customer_id"),)
        snapshot = SchemaIndexSnapshot(
            schema_fingerprint="test",
            tables=(),
            columns=(),
            join_edges=edges,
            metadata={},
        )
        expanded = expand_with_bridge_tables(["orders"], snapshot)
        assert expanded.core_tables == ("orders",)
        assert expanded.bridge_tables == ()
        assert expanded.all_tables == ("orders",)

    def test_two_direct_connected_tables(self) -> None:
        edges = (JoinEdge("orders", "customer_id", "customers", "customer_id"),)
        snapshot = SchemaIndexSnapshot(
            schema_fingerprint="test",
            tables=(),
            columns=(),
            join_edges=edges,
            metadata={},
        )
        expanded = expand_with_bridge_tables(["orders", "customers"], snapshot)
        assert expanded.core_tables == ("orders", "customers")
        assert expanded.bridge_tables == ()
        assert set(expanded.all_tables) == {"orders", "customers"}

    def test_bridge_table_added(self) -> None:
        # orders -> order_items -> products
        edges = (
            JoinEdge("orders", "order_id", "order_items", "order_id"),
            JoinEdge("order_items", "product_id", "products", "product_id"),
        )
        snapshot = SchemaIndexSnapshot(
            schema_fingerprint="test",
            tables=(),
            columns=(),
            join_edges=edges,
            metadata={},
        )
        expanded = expand_with_bridge_tables(["orders", "products"], snapshot)
        assert "order_items" in expanded.bridge_tables
        assert "order_items" in expanded.all_tables
        assert len(expanded.all_tables) == 3

    def test_bridge_table_limit(self) -> None:
        # Many bridge tables possible, should respect limit
        edges = tuple(JoinEdge(f"t{i}", "id", f"t{i + 1}", "id") for i in range(10))
        snapshot = SchemaIndexSnapshot(
            schema_fingerprint="test",
            tables=(),
            columns=(),
            join_edges=edges,
            metadata={},
        )
        expanded = expand_with_bridge_tables(["t0", "t9"], snapshot, max_bridge_tables=2)
        assert len(expanded.bridge_tables) <= 2


class TestGetJoinHints:
    """Tests for join hint generation."""

    def test_hints_for_bridge_paths(self) -> None:
        edges = (
            JoinEdge("orders", "order_id", "order_items", "order_id", confidence=0.9),
            JoinEdge("order_items", "product_id", "products", "product_id", confidence=0.8),
        )
        snapshot = SchemaIndexSnapshot(
            schema_fingerprint="test",
            tables=(),
            columns=(),
            join_edges=edges,
            metadata={},
        )
        expanded = expand_with_bridge_tables(["orders", "products"], snapshot)
        hints = get_join_hints(expanded)
        assert len(hints) == 1
        assert "orders -> order_items -> products" in hints[0]
        assert "confidence" in hints[0]
