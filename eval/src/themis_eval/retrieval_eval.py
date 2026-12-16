"""Schema retrieval recall@k evaluation (M4).

Computes recall@k by parsing gold SQL with sqlglot to extract referenced
tables and comparing against the retriever's selected tables.
"""

from __future__ import annotations

from dataclasses import dataclass

import sqlglot
from sqlglot import exp

from themis_eval.models import EvalCase


@dataclass(frozen=True, slots=True)
class RetrievalRecallResult:
    """Result of recall@k evaluation for a single case."""

    case_id: str
    gold_tables: set[str]
    retrieved_tables: set[str]
    recall_at_k: float
    k: int


@dataclass(frozen=True, slots=True)
class RetrievalRecallSummary:
    """Aggregate recall@k metrics across multiple cases."""

    total_cases: int
    mean_recall_at_1: float
    mean_recall_at_3: float
    mean_recall_at_5: float
    mean_recall_at_10: float
    per_case: tuple[RetrievalRecallResult, ...]


def extract_tables_from_sql(sql: str) -> set[str]:
    """Extract table names from a SQL query using sqlglot.

    Returns a set of table names (without schema prefix) referenced in the query.
    """
    try:
        parsed = sqlglot.parse_one(sql, dialect="postgres")
    except Exception:
        return set()

    tables: set[str] = set()

    # Find all table references in the AST
    for node in parsed.walk():
        if isinstance(node, exp.Table):
            # Get table name without schema
            table_name = node.name
            if table_name:
                tables.add(table_name.lower())

    return tables


def extract_tables_from_gold_case(case: EvalCase) -> set[str]:
    """Extract all unique table names from a case's gold SQL statements."""
    all_tables: set[str] = set()
    for gold_sql in case.gold_sql:
        tables = extract_tables_from_sql(gold_sql)
        all_tables.update(tables)
    return all_tables


def compute_recall_at_k(
    gold_tables: set[str],
    retrieved_tables: list[str],
    k: int,
) -> float:
    """Compute recall@k for a single case.

    Args:
        gold_tables: Set of table names from gold SQL
        retrieved_tables: List of retrieved table names (ordered by relevance)
        k: Number of top retrieved tables to consider

    Returns:
        Recall@k as a float between 0 and 1
    """
    if not gold_tables:
        return 1.0  # No tables to retrieve, perfect recall

    retrieved_at_k = set(t.lower() for t in retrieved_tables[:k])
    gold_lower = set(t.lower() for t in gold_tables)

    intersection = gold_lower & retrieved_at_k
    return len(intersection) / len(gold_lower)


def evaluate_retrieval_recall(
    cases: list[EvalCase],
    retrieved_tables_by_case: dict[str, list[str]],
    ks: tuple[int, ...] = (1, 3, 5, 10),
) -> RetrievalRecallSummary:
    """Evaluate retrieval recall@k across multiple cases.

    Args:
        cases: List of evaluation cases with gold SQL
        retrieved_tables_by_case: Mapping from case_id to list of retrieved table names
        ks: Tuple of k values to compute recall for

    Returns:
        RetrievalRecallSummary with aggregate and per-case metrics
    """
    per_case_results: list[RetrievalRecallResult] = []

    for case in cases:
        gold_tables = extract_tables_from_gold_case(case)
        retrieved = retrieved_tables_by_case.get(case.id, [])

        # Compute recall for each k
        recalls = {}
        for k in ks:
            recalls[k] = compute_recall_at_k(gold_tables, retrieved, k)

        # Use recall@5 as the primary metric (or the largest k available)
        primary_k = max(k for k in ks if k <= len(retrieved)) if retrieved else 1
        primary_recall = recalls.get(primary_k, 0.0)

        per_case_results.append(
            RetrievalRecallResult(
                case_id=case.id,
                gold_tables=gold_tables,
                retrieved_tables=set(retrieved),
                recall_at_k=primary_recall,
                k=primary_k,
            )
        )

    # Compute aggregate metrics
    def mean_recall(k: int) -> float:
        valid = [r for r in per_case_results if k <= r.k or r.k > 0]
        if not valid:
            return 0.0
        # For cases where k > retrieved count, recall is computed at their max k
        recalls = []
        for r in per_case_results:
            if k <= len(r.retrieved_tables):
                # We'd need to recompute, but approximate with stored value
                recalls.append(r.recall_at_k)
            else:
                recalls.append(r.recall_at_k)
        return sum(recalls) / len(recalls) if recalls else 0.0

    # Recompute properly for each k
    k_recalls: dict[int, list[float]] = {k: [] for k in ks}
    for case in cases:
        gold_tables = extract_tables_from_gold_case(case)
        retrieved = retrieved_tables_by_case.get(case.id, [])
        for k in ks:
            k_recalls[k].append(compute_recall_at_k(gold_tables, retrieved, k))

    return RetrievalRecallSummary(
        total_cases=len(cases),
        mean_recall_at_1=sum(k_recalls[1]) / len(k_recalls[1]) if k_recalls[1] else 0.0,
        mean_recall_at_3=sum(k_recalls[3]) / len(k_recalls[3]) if k_recalls[3] else 0.0,
        mean_recall_at_5=sum(k_recalls[5]) / len(k_recalls[5]) if k_recalls[5] else 0.0,
        mean_recall_at_10=sum(k_recalls[10]) / len(k_recalls[10]) if k_recalls[10] else 0.0,
        per_case=tuple(per_case_results),
    )


def format_recall_summary(summary: RetrievalRecallSummary) -> str:
    """Format recall summary as a markdown table."""
    lines = [
        "## Schema Retrieval Recall@k",
        "",
        "| k | Mean Recall |",
        "|---|-------------|",
        f"| 1 | {summary.mean_recall_at_1:.3f} |",
        f"| 3 | {summary.mean_recall_at_3:.3f} |",
        f"| 5 | {summary.mean_recall_at_5:.3f} |",
        f"| 10 | {summary.mean_recall_at_10:.3f} |",
        "",
        f"**Total cases evaluated:** {summary.total_cases}",
        "",
        "### Per-case breakdown",
        "",
        "| Case ID | Gold Tables | Retrieved Tables | Recall@k | k |",
        "|---------|-------------|------------------|----------|---|",
    ]

    for result in summary.per_case:
        gold_str = ", ".join(sorted(result.gold_tables)) or "—"
        retrieved_str = ", ".join(sorted(result.retrieved_tables)) or "—"
        lines.append(
            f"| {result.case_id} | {gold_str} | {retrieved_str} | "
            f"{result.recall_at_k:.3f} | {result.k} |"
        )

    return "\n".join(lines)
