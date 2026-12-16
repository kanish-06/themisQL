import threading
from types import SimpleNamespace
from typing import Any

import psycopg
import pytest
from themis_core.executor import ExecutionError, execute_readonly
from themis_core.guardrails import validate_sql
from themis_core.role_settings import StatementTimeout
from themis_core.schema import SchemaColumn, SchemaSnapshot, SchemaView


def _validated(sql: str = "SELECT n FROM t", *, max_rows: int = 200) -> Any:
    schema = SchemaSnapshot(
        views=(
            SchemaView(
                name="t",
                comment=None,
                columns=(SchemaColumn("n", "integer", True, None),),
            ),
        )
    )
    return validate_sql(sql, schema, max_rows=max_rows)


class _FakeCursor:
    def __init__(
        self,
        recorder: list[str],
        rows: list[tuple[Any, ...]],
        columns: list[str],
        error: Exception | None = None,
        on_execute: Any = None,
    ) -> None:
        self._recorder = recorder
        self._rows = rows
        self._error = error
        self._on_execute = on_execute
        self.description = [SimpleNamespace(name=name) for name in columns]

    def __enter__(self) -> "_FakeCursor":
        return self

    def __exit__(self, *exc_info: object) -> None:
        return None

    def execute(self, sql: str) -> None:
        self._recorder.append(sql)
        if sql.startswith("SELECT"):
            if self._on_execute is not None:
                self._on_execute()
            if self._error is not None:
                raise self._error

    def fetchmany(self, size: int) -> list[tuple[Any, ...]]:
        return self._rows[:size]


class _FakeConnection:
    def __init__(self, recorder: list[str], cursor: _FakeCursor) -> None:
        self._recorder = recorder
        self._cursor = cursor

    def cursor(self) -> _FakeCursor:
        return self._cursor

    def cancel(self) -> None:
        self._recorder.append("CANCEL")

    def rollback(self) -> None:
        self._recorder.append("ROLLBACK")

    def close(self) -> None:
        self._recorder.append("CLOSE")


def _make_connect(
    recorder: list[str],
    *,
    rows: list[tuple[Any, ...]] | None = None,
    columns: list[str] | None = None,
    error: Exception | None = None,
    on_execute: Any = None,
) -> tuple[Any, _FakeConnection]:
    cursor = _FakeCursor(recorder, rows or [], columns or ["value"], error, on_execute)
    connection = _FakeConnection(recorder, cursor)

    def connect(dsn: str, **kwargs: Any) -> _FakeConnection:
        recorder.append(f"CONNECT {dsn} {sorted(kwargs.items())}")
        return connection

    return connect, connection


def test_executes_begin_set_local_fetch_and_rollback() -> None:
    recorder: list[str] = []
    connect, _ = _make_connect(recorder, rows=[(1,), (2,)], columns=["n"])
    query = _validated("SELECT n FROM t LIMIT 10")

    result = execute_readonly(
        "postgresql://test/db",
        query,
        max_rows=1,
        statement_timeout=StatementTimeout(raw="3s", seconds=3.0),
        connect=connect,
    )

    assert recorder[0].startswith("CONNECT postgresql://test/db")
    assert recorder[1] == "BEGIN READ ONLY"
    assert recorder[2] == "SET LOCAL statement_timeout = '3s'"
    assert recorder[3] == query.sql
    assert recorder[-2:] == ["ROLLBACK", "CLOSE"]
    assert result.columns == ("n",)
    assert result.rows == ((1,),)
    assert result.truncated is True
    assert result.row_count == 1


def test_exact_row_cap_is_not_truncated() -> None:
    recorder: list[str] = []
    connect, _ = _make_connect(recorder, rows=[(1,)], columns=["n"])

    result = execute_readonly(
        "postgresql://test/db",
        _validated(),
        max_rows=1,
        statement_timeout="3s",
        connect=connect,
    )

    assert result.truncated is False
    assert result.rows == ((1,),)


def test_uses_single_source_timeout_when_not_supplied(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("ASK_READONLY_STATEMENT_TIMEOUT", raising=False)
    recorder: list[str] = []
    connect, _ = _make_connect(recorder, rows=[], columns=["n"])

    execute_readonly(
        "postgresql://test/db",
        _validated("SELECT 1 FROM t"),
        statement_timeout=None,
        connect=connect,
    )

    assert "SET LOCAL statement_timeout = '3s'" in recorder


def test_rolls_back_and_wraps_timeout_errors() -> None:
    recorder: list[str] = []
    error = psycopg.errors.QueryCanceled("canceling statement due to statement timeout")
    connect, _ = _make_connect(recorder, error=error)

    with pytest.raises(ExecutionError) as exc_info:
        execute_readonly(
            "postgresql://test/db",
            _validated(),
            statement_timeout=StatementTimeout(raw="100ms", seconds=0.1),
            connect=connect,
        )

    assert exc_info.value.timed_out is True
    assert "statement timeout" in str(exc_info.value)
    assert recorder[-2:] == ["ROLLBACK", "CLOSE"]


def test_marks_connection_failures_as_transient_infra_errors() -> None:
    recorder: list[str] = []
    error = psycopg.OperationalError('could not connect to server: host "db.internal" refused')
    connect, _ = _make_connect(recorder, error=error)

    with pytest.raises(ExecutionError) as exc_info:
        execute_readonly(
            "postgresql://test/db",
            _validated(),
            statement_timeout=StatementTimeout(raw="3s", seconds=3.0),
            connect=connect,
        )

    assert exc_info.value.transient is True
    assert exc_info.value.timed_out is False
    assert "db.internal" not in str(exc_info.value)


def test_app_side_watchdog_cancels_slow_query() -> None:
    recorder: list[str] = []
    cancelled = threading.Event()

    def slow_execute() -> None:
        if not cancelled.wait(timeout=2.0):
            raise AssertionError("watchdog did not cancel in time")
        raise psycopg.errors.QueryCanceled("canceling statement due to user request")

    connect, connection = _make_connect(recorder, on_execute=slow_execute)
    original_cancel = connection.cancel

    def cancel() -> None:
        original_cancel()
        cancelled.set()

    connection.cancel = cancel  # type: ignore[method-assign]

    with pytest.raises(ExecutionError) as exc_info:
        execute_readonly(
            "postgresql://test/db",
            _validated(),
            statement_timeout=StatementTimeout(raw="3s", seconds=3.0),
            app_timeout_seconds=0.05,
            connect=connect,
        )

    assert exc_info.value.timed_out is True
    assert "CANCEL" in recorder
    assert recorder[-2:] == ["ROLLBACK", "CLOSE"]


def test_rejects_raw_string_query() -> None:
    with pytest.raises(TypeError, match="ValidatedSQL"):
        execute_readonly("postgresql://test/db", "SELECT 1")  # type: ignore[arg-type]


def test_rejects_invalid_max_rows() -> None:
    with pytest.raises(ValueError, match="max_rows"):
        execute_readonly("postgresql://test/db", _validated(), max_rows=0)


def test_rejects_invalid_app_timeout() -> None:
    with pytest.raises(ValueError, match="app_timeout_seconds"):
        execute_readonly("postgresql://test/db", _validated(), app_timeout_seconds=0)
