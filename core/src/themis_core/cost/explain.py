"""Read-only PostgreSQL ``EXPLAIN (FORMAT JSON)`` execution.

The explainer accepts only :class:`ValidatedSQL` minted by the guardrail
engine. It runs ``EXPLAIN (FORMAT JSON) <sql>`` inside an explicit
``BEGIN READ ONLY`` transaction with ``SET LOCAL statement_timeout`` and always
rolls back. It never uses ``ANALYZE``, so the statement is planned, not
executed, and no data is scanned or side effects triggered.
"""

from __future__ import annotations

import contextlib
from collections.abc import Callable
from typing import Any

import psycopg

from themis_core.cost.plan import ExplainSummary, parse_explain_json
from themis_core.executor import DEFAULT_CONNECT_TIMEOUT_SECONDS
from themis_core.guardrails import ValidatedSQL
from themis_core.role_settings import StatementTimeout, load_statement_timeout
from themis_core.sanitization import sanitize_error

ConnectFactory = Callable[..., Any]


class ExplainError(RuntimeError):
    """A sanitized EXPLAIN failure; never contains the DSN."""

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


def explain_validated_readonly(
    dsn: str,
    query: ValidatedSQL,
    *,
    statement_timeout: StatementTimeout | str | None = None,
    connect_timeout: int = DEFAULT_CONNECT_TIMEOUT_SECONDS,
    connect: ConnectFactory | None = None,
) -> ExplainSummary:
    """Run ``EXPLAIN (FORMAT JSON)`` for one validated query and parse the plan.

    The transaction is strictly read-only and is rolled back unconditionally in
    a ``finally`` block. Only the validated SQL text is interpolated after the
    fixed ``EXPLAIN (FORMAT JSON)`` prefix; ``ANALYZE`` is never emitted.
    """

    if not isinstance(query, ValidatedSQL):
        raise TypeError(
            "explain_validated_readonly accepts only ValidatedSQL minted by validate_sql"
        )
    if connect_timeout < 1:
        raise ValueError("connect_timeout must be at least 1")

    timeout = _resolve_timeout(statement_timeout)
    connector = connect if connect is not None else psycopg.connect
    connection: Any | None = None

    try:
        connection = connector(
            dsn,
            connect_timeout=connect_timeout,
            autocommit=True,
        )
        with connection.cursor() as cursor:
            cursor.execute("BEGIN READ ONLY")
            # ``timeout.raw`` is regex-validated to digits plus ms/s/min, so this
            # is safe to interpolate into a SET LOCAL statement.
            cursor.execute(f"SET LOCAL statement_timeout = '{timeout.raw}'")
            cursor.execute(f"EXPLAIN (FORMAT JSON) {query.sql}")
            row = cursor.fetchone()
        if row is None:
            raise ExplainError("EXPLAIN returned no plan")
        try:
            return parse_explain_json(row[0])
        except ValueError as exc:
            raise ExplainError(str(exc)) from exc
    except psycopg.Error as exc:
        raise ExplainError(
            sanitize_error(str(exc)),
            sqlstate=exc.sqlstate,
            timed_out=isinstance(exc, psycopg.errors.QueryCanceled),
            transient=isinstance(exc, psycopg.OperationalError),
        ) from exc
    finally:
        if connection is not None:
            with contextlib.suppress(psycopg.Error):
                connection.rollback()
            connection.close()


def _resolve_timeout(value: StatementTimeout | str | None) -> StatementTimeout:
    if isinstance(value, StatementTimeout):
        return value
    if isinstance(value, str):
        return load_statement_timeout(value)
    return load_statement_timeout()
