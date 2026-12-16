"""Hardened PostgreSQL read-only query executor.

The executor accepts only :class:`themis_core.guardrails.ValidatedSQL` minted by
the AST guardrail engine, so raw or unvalidated SQL strings cannot be executed.
Every call wraps execution in an explicit ``BEGIN READ ONLY`` transaction,
applies ``SET LOCAL statement_timeout`` from the single ``role_settings.env``
constant, fetches ``max_rows + 1`` rows to detect truncation, always issues
``ROLLBACK`` in a ``finally`` block, and has an app-side cancellation watchdog as
a backstop if the database-side timeout does not fire.
"""

from __future__ import annotations

import contextlib
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

import psycopg

from themis_core.guardrails import ValidatedSQL
from themis_core.role_settings import StatementTimeout, load_statement_timeout
from themis_core.sanitization import sanitize_error

DEFAULT_MAX_ROWS = 200
DEFAULT_CONNECT_TIMEOUT_SECONDS = 5

ConnectFactory = Callable[..., Any]


class ExecutionError(RuntimeError):
    """A sanitized query-execution failure; never contains the DSN."""

    def __init__(
        self,
        message: str,
        *,
        sqlstate: str | None = None,
        timed_out: bool = False,
        transient: bool = False,
    ) -> None:
        super().__init__(message)
        self.sqlstate = sqlstate
        self.timed_out = timed_out
        self.transient = transient


@dataclass(frozen=True, slots=True)
class ExecutionResult:
    """Materialized, row-capped query result."""

    columns: tuple[str, ...]
    rows: tuple[tuple[Any, ...], ...]
    truncated: bool
    row_count: int
    elapsed_ms: float


def execute_readonly(
    dsn: str,
    query: ValidatedSQL,
    *,
    max_rows: int = DEFAULT_MAX_ROWS,
    statement_timeout: StatementTimeout | str | None = None,
    connect_timeout: int = DEFAULT_CONNECT_TIMEOUT_SECONDS,
    app_timeout_seconds: float | None = None,
    connect: ConnectFactory | None = None,
) -> ExecutionResult:
    """Execute one guardrail-minted SQL query in a rolled-back read-only transaction.

    Only :class:`ValidatedSQL` instances minted by
    :func:`themis_core.guardrails.validate_sql` are accepted; passing a raw string
    raises ``TypeError`` by construction.

    The connection uses ``autocommit=True`` so the explicit ``BEGIN READ ONLY``
    below is the transaction boundary; ``SET LOCAL`` applies inside it and the
    final ``ROLLBACK`` always ends it. ``fetchmany(max_rows + 1)`` distinguishes
    an exactly-full result from a truncated one. A daemon timer calls
    ``connection.cancel()`` after ``app_timeout_seconds`` (default:
    statement timeout plus one second grace) as an app-side backstop.
    """

    if not isinstance(query, ValidatedSQL):
        raise TypeError("execute_readonly accepts only ValidatedSQL minted by validate_sql")
    if max_rows < 1:
        raise ValueError("max_rows must be at least 1")
    if connect_timeout < 1:
        raise ValueError("connect_timeout must be at least 1")
    if app_timeout_seconds is not None and app_timeout_seconds <= 0:
        raise ValueError("app_timeout_seconds must be positive")

    timeout = _resolve_timeout(statement_timeout)
    backstop_seconds = (
        app_timeout_seconds if app_timeout_seconds is not None else timeout.seconds + 1.0
    )
    connector = connect if connect is not None else psycopg.connect
    connection: Any | None = None
    started = time.perf_counter()
    finished = threading.Event()
    watchdog: threading.Timer | None = None

    try:
        connection = connector(
            dsn,
            connect_timeout=connect_timeout,
            autocommit=True,
        )
        with connection.cursor() as cursor:
            cursor.execute("BEGIN READ ONLY")
            # ``timeout.raw`` is regex-validated to digits plus ms/s/min, so this
            # is safe to interpolate into a SET LOCAL statement (SET does not
            # accept bind parameters).
            cursor.execute(f"SET LOCAL statement_timeout = '{timeout.raw}'")

            def _cancel_query() -> None:
                if not finished.is_set() and connection is not None:
                    with contextlib.suppress(Exception):
                        connection.cancel()

            watchdog = threading.Timer(backstop_seconds, _cancel_query)
            watchdog.daemon = True
            watchdog.start()
            try:
                cursor.execute(query.sql)
                columns = _column_names(cursor)
                fetched = tuple(cursor.fetchmany(max_rows + 1))
            finally:
                finished.set()
                if watchdog is not None:
                    watchdog.cancel()
        truncated = len(fetched) > max_rows
        rows = fetched[:max_rows]
        elapsed_ms = (time.perf_counter() - started) * 1000.0
        return ExecutionResult(
            columns=columns,
            rows=rows,
            truncated=truncated,
            row_count=len(rows),
            elapsed_ms=elapsed_ms,
        )
    except psycopg.Error as exc:
        raise ExecutionError(
            sanitize_error(str(exc)),
            sqlstate=exc.sqlstate,
            timed_out=isinstance(exc, psycopg.errors.QueryCanceled),
            transient=isinstance(exc, psycopg.OperationalError),
        ) from exc
    finally:
        finished.set()
        if watchdog is not None:
            watchdog.cancel()
        if connection is not None:
            # Unconditional ROLLBACK: successful reads are never committed.
            with contextlib.suppress(psycopg.Error):
                connection.rollback()
            connection.close()


def _resolve_timeout(value: StatementTimeout | str | None) -> StatementTimeout:
    if isinstance(value, StatementTimeout):
        return value
    if isinstance(value, str):
        return load_statement_timeout(value)
    return load_statement_timeout()


def _column_names(cursor: Any) -> tuple[str, ...]:
    description = getattr(cursor, "description", None)
    if description is None:
        return ()
    return tuple(str(column.name) for column in description)


def _sanitize_error(exc: psycopg.Error) -> str:
    """Backwards-compatible wrapper around the shared sanitizer."""

    return sanitize_error(str(exc) or type(exc).__name__)
