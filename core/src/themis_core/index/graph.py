"""FK/join graph expansion for schema pruning (M4).

Finds shortest join paths between retrieved tables and adds bridge tables.
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass

from themis_core.index.schema import JoinEdge, SchemaIndexSnapshot


@dataclass(frozen=True, slots=True)
class JoinPath:
    """A join path between two tables."""

    tables: tuple[str, ...]  # Ordered tables in the path
    edges: tuple[JoinEdge, ...]  # Join edges connecting them
    total_confidence: float


@dataclass(frozen=True, slots=True)
class ExpandedSchema:
    """Schema expanded with bridge tables for joins."""

    core_tables: tuple[str, ...]  # Originally retrieved tables
    bridge_tables: tuple[str, ...]  # Added bridge tables
    all_tables: tuple[str, ...]  # Union, ordered for rendering
    join_edges: tuple[JoinEdge, ...]  # All relevant join edges
    join_paths: tuple[JoinPath, ...]  # Paths between core tables


def build_join_graph(snapshot: SchemaIndexSnapshot) -> dict[str, list[JoinEdge]]:
    """Build adjacency list from join edges."""
    graph: dict[str, list[JoinEdge]] = {}
    for edge in snapshot.join_edges:
        if edge.from_table not in graph:
            graph[edge.from_table] = []
        graph[edge.from_table].append(edge)
        # Also add reverse edge for undirected traversal
        if edge.to_table not in graph:
            graph[edge.to_table] = []
        # Create reverse edge
        reverse_edge = JoinEdge(
            from_table=edge.to_table,
            from_column=edge.to_column,
            to_table=edge.from_table,
            to_column=edge.from_column,
            join_type=edge.join_type,
            confidence=edge.confidence,
            source=edge.source,
        )
        graph[edge.to_table].append(reverse_edge)
    return graph


def find_shortest_join_path(
    graph: dict[str, list[JoinEdge]],
    from_table: str,
    to_table: str,
    max_hops: int = 4,
) -> JoinPath | None:
    """Find shortest join path between two tables using BFS.

    Returns JoinPath with tables and edges, or None if no path within max_hops.
    """
    if from_table == to_table:
        return JoinPath(
            tables=(from_table,),
            edges=(),
            total_confidence=1.0,
        )

    if from_table not in graph or to_table not in graph:
        return None

    queue: deque[tuple[str, list[str], list[JoinEdge], float]] = deque()
    queue.append((from_table, [from_table], [], 1.0))
    visited: set[str] = {from_table}

    while queue:
        current, path_tables, path_edges, confidence = queue.popleft()

        # path_tables includes start table, so hops = len(path_tables) - 1
        if len(path_tables) - 1 >= max_hops:
            continue

        for edge in graph.get(current, []):
            next_table = edge.to_table
            next_confidence = confidence * edge.confidence

            if next_table == to_table:
                # Found path
                full_tables = [*path_tables, next_table]
                full_edges = [*path_edges, edge]
                return JoinPath(
                    tables=tuple(full_tables),
                    edges=tuple(full_edges),
                    total_confidence=next_confidence,
                )

            if next_table not in visited:
                visited.add(next_table)
                queue.append(
                    (
                        next_table,
                        [*path_tables, next_table],
                        [*path_edges, edge],
                        next_confidence,
                    )
                )

    return None


def expand_with_bridge_tables(
    core_tables: list[str],
    snapshot: SchemaIndexSnapshot,
    *,
    max_bridge_tables: int = 4,
    max_hops: int = 3,
) -> ExpandedSchema:
    """Expand a set of core tables with bridge tables for joins.

    Finds shortest paths between all pairs of core tables and adds
    intermediate (bridge) tables up to the limit.
    """
    if len(core_tables) <= 1:
        return ExpandedSchema(
            core_tables=tuple(core_tables),
            bridge_tables=(),
            all_tables=tuple(core_tables),
            join_edges=(),
            join_paths=(),
        )

    graph = build_join_graph(snapshot)
    core_set = set(core_tables)
    bridge_tables: set[str] = set()
    all_paths: list[JoinPath] = []
    used_edges: set[tuple[str, str, str, str]] = set()

    # Find paths between all pairs of core tables
    for i, t1 in enumerate(core_tables):
        for t2 in core_tables[i + 1 :]:
            path = find_shortest_join_path(graph, t1, t2, max_hops=max_hops)
            if path and len(path.tables) > 2:
                # Has bridge tables
                for table in path.tables[1:-1]:  # Exclude endpoints
                    if table not in core_set:
                        bridge_tables.add(table)
                all_paths.append(path)

                # Track edges
                for edge in path.edges:
                    key = (edge.from_table, edge.from_column, edge.to_table, edge.to_column)
                    used_edges.add(key)

    # Limit bridge tables
    bridge_list = list(bridge_tables)[:max_bridge_tables]

    # Collect all relevant edges (core-to-core, core-to-bridge, bridge-to-bridge)
    all_relevant_tables = core_set.union(set(bridge_list))
    relevant_edges = []
    for edge in snapshot.join_edges:
        if edge.from_table in all_relevant_tables and edge.to_table in all_relevant_tables:
            relevant_edges.append(edge)

    # Order tables: core first (preserving input order), then bridges
    ordered_tables = list(core_tables)
    for t in bridge_list:
        if t not in ordered_tables:
            ordered_tables.append(t)

    return ExpandedSchema(
        core_tables=tuple(core_tables),
        bridge_tables=tuple(bridge_list),
        all_tables=tuple(ordered_tables),
        join_edges=tuple(relevant_edges),
        join_paths=tuple(all_paths),
    )


def get_join_hints(expanded: ExpandedSchema) -> list[str]:
    """Generate human-readable join hints for the expanded schema."""
    hints = []
    for path in expanded.join_paths:
        if len(path.tables) > 2:
            bridge = " -> ".join(path.tables)
            hints.append(f"Join path: {bridge} (confidence: {path.total_confidence:.2f})")
    return hints
