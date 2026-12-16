from typing import Any

import psycopg
import pytest
from themis_core.cost.explain import ExplainError, explain_validated_readonly
from themis_core.guardrails import ValidatedSQL, validate_sql
from themis_core.role_settings import StatementTimeout
from themis_core.schema import SchemaColumn, SchemaSnapshot, SchemaView

TIMEOUT = StatementTimeout(raw="3s", seconds=3.0)


def _validated(sql: str = "SELECT n FROM t") -> ValidatedSQL:
    schema = SchemaSnapshot(
        views=(
            SchemaView(
                name="t",
                comment=None,
                columns=(SchemaColumn("n", "integer", True, None),),
            ),
        )
    )
    return validate_sql(sql, schema, max_rows=200)


def _plan_rows() -> list[dict[str, Any]]:
    return [
        {
            "Plan": {
                "Node Type": "Seq Scan",
                "Relation Name": "t",
                "Plan Rows": 10,
                "Total Cost": 1.05,
            }
        }
    ]


class _FakeCursor:
    def __init__(
        self,
        recorder: list[str],
        row: tuple[Any, ...] | None,
        error: Exception | None = None,
    ) -> None:
        self._recorder = recorder
        self._row = row
        self._error = error

    def __enter__(self) -> "_FakeCursor":
        return self

    def __exit__(self, *exc_info: object) -> None:
        return None

    def execute(self, sql: str) -> None:
        self._recorder.append(sql)
        if sql.startswith("EXPLAIN") and self._error is not None:
            raise self._error

    def fetchone(self) -> tuple[Any, ...] | None:
        return self._row


class _FakeConnection:
    def __init__(self, recorder: list[str], cursor: _FakeCursor) -> None:
        self._recorder = recorder
        self._cursor = cursor

    def cursor(self) -> _FakeCursor:
        return self._cursor

    def rollback(self) -> None:
        self._recorder.append("ROLLBACK")

    def close(self) -> None:
        self._recorder.append("CLOSE")


def _connect_factory(
    recorder: list[str],
    row: tuple[Any, ...] | None,
    error: Exception | None = None,
) -> Any:
    def _connect(dsn: str, **kwargs: Any) -> _FakeConnection:
        recorder.append(f"CONNECT {dsn} autocommit={kwargs.get('autocommit')}")
        return _FakeConnection(recorder, _FakeCursor(recorder, row, error))

    return _connect


def test_explain_runs_strictly_read_only_without_analyze() -> None:
    recorder: list[str] = []
    query = _validated()

    summary = explain_validated_readonly(
        "postgresql://ask_readonly@localhost/db",
        query,
        statement_timeout=TIMEOUT,
        connect=_connect_factory(recorder, (_plan_rows(),)),
    )

    explain_statements = [item for item in recorder if item.startswith("EXPLAIN")]
    assert len(explain_statements) == 1
    assert explain_statements[0] == f"EXPLAIN (FORMAT JSON) {query.sql}"
    assert all("ANALYZE" not in item.upper() for item in recorder)
    assert recorder[:3] == [
        "CONNECT postgresql://ask_readonly@localhost/db autocommit=True",
        "BEGIN READ ONLY",
        "SET LOCAL statement_timeout = '3s'",
    ]
    assert recorder[-2:] == ["ROLLBACK", "CLOSE"]
    assert summary.root_node_type == "Seq Scan"
    assert summary.root_total_cost == 1.05


def test_explain_rolls_back_and_closes_even_on_database_error() -> None:
    recorder: list[str] = []
    error = psycopg.errors.QueryCanceled("canceling statement due to statement timeout")

    with pytest.raises(ExplainError) as exc_info:
        explain_validated_readonly(
            "postgresql://ask_readonly@localhost/db",
            _validated(),
            statement_timeout=TIMEOUT,
            connect=_connect_factory(recorder, (None,), error=error),
        )

    assert exc_info.value.timed_out is True
    assert exc_info.value.sqlstate is not None
    assert recorder[-2:] == ["ROLLBACK", "CLOSE"]


def test_explain_rolls_back_on_invalid_plan_json() -> None:
    recorder: list[str] = []

    with pytest.raises(ExplainError):
        explain_validated_readonly(
            "postgresql://ask_readonly@localhost/db",
            _validated(),
            statement_timeout=TIMEOUT,
            connect=_connect_factory(recorder, ("not-json",)),
        )

    assert recorder[-2:] == ["ROLLBACK", "CLOSE"]


def test_explain_rejects_raw_sql_strings() -> None:
    with pytest.raises(TypeError, match="ValidatedSQL"):
        explain_validated_readonly(
            "postgresql://ask_readonly@localhost/db",
            "SELECT n FROM t",  # type: ignore[arg-type]
            statement_timeout=TIMEOUT,
        )


def test_explain_accepts_psycopg_decoded_json_row() -> None:
    recorder: list[str] = []
    summary = explain_validated_readonly(
        "postgresql://ask_readonly@localhost/db",
        _validated(),
        statement_timeout=TIMEOUT,
        connect=_connect_factory(recorder, (_plan_rows(),)),
    )

    assert summary.node_count == 1
