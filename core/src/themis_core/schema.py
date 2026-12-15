"""Introspection and deterministic full-DDL rendering for ``analytics`` views.

C0 supplies the generator with every curated view, column type, NOT NULL flag and
comment. The rendered text is a synthetic ``CREATE VIEW`` contract (view bodies
are intentionally omitted because they reference the unreachable ``warehouse``
schema), and its SHA-256 fingerprint is used as provenance.
"""

from __future__ import annotations

import hashlib
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

import psycopg

DEFAULT_CONNECT_TIMEOUT_SECONDS = 5

ConnectFactory = Callable[..., Any]

_INTROSPECTION_SQL = """
SELECT
    c.relname AS view_name,
    a.attname AS column_name,
    pg_catalog.format_type(a.atttypid, a.atttypmod) AS data_type,
    a.attnotnull AS not_null,
    pg_catalog.col_description(c.oid, a.attnum) AS column_comment,
    pg_catalog.obj_description(c.oid, 'pg_class') AS view_comment
FROM pg_catalog.pg_class AS c
JOIN pg_catalog.pg_namespace AS n ON n.oid = c.relnamespace
JOIN pg_catalog.pg_attribute AS a ON a.attrelid = c.oid
WHERE n.nspname = 'analytics'
  AND c.relkind = 'v'
  AND a.attnum > 0
  AND NOT a.attisdropped
ORDER BY c.relname, a.attnum;
"""


class SchemaIntrospectionError(RuntimeError):
    """Raised when the ``analytics`` schema cannot be introspected."""


@dataclass(frozen=True, slots=True)
class SchemaColumn:
    """One column in a curated analytics view."""

    name: str
    data_type: str
    not_null: bool
    comment: str | None


@dataclass(frozen=True, slots=True)
class SchemaView:
    """One curated analytics view and its ordered columns."""

    name: str
    comment: str | None
    columns: tuple[SchemaColumn, ...]


@dataclass(frozen=True, slots=True)
class SchemaSnapshot:
    """Deterministic snapshot of every view visible to ``ask_readonly``."""

    views: tuple[SchemaView, ...]


def introspect_analytics(
    dsn: str,
    *,
    connect_timeout: int = DEFAULT_CONNECT_TIMEOUT_SECONDS,
    connect: ConnectFactory | None = None,
) -> SchemaSnapshot:
    """Read ``analytics`` view and column metadata from ``pg_catalog``.

    This only reads catalog metadata through the same ``ask_readonly`` role. The
    connection is autocommit because no transaction is needed for a catalog read.
    """

    if connect_timeout < 1:
        raise ValueError("connect_timeout must be at least 1")
    connector = connect if connect is not None else psycopg.connect
    connection: Any | None = None

    try:
        connection = connector(
            dsn,
            connect_timeout=connect_timeout,
            autocommit=True,
        )
        with connection.cursor() as cursor:
            cursor.execute(_INTROSPECTION_SQL)
            rows = cursor.fetchall()
    except psycopg.Error as exc:
        first_line = str(exc).strip().splitlines()[0] if str(exc).strip() else type(exc).__name__
        raise SchemaIntrospectionError(
            f"analytics introspection failed: {first_line[:500]}"
        ) from exc
    finally:
        if connection is not None:
            connection.close()

    snapshot = _rows_to_snapshot(rows)
    if not snapshot.views:
        raise SchemaIntrospectionError("analytics schema contains no views")
    return snapshot


def _rows_to_snapshot(rows: list[tuple[Any, ...]]) -> SchemaSnapshot:
    views: list[SchemaView] = []
    current_name: str | None = None
    current_comment: str | None = None
    current_columns: list[SchemaColumn] = []

    def flush() -> None:
        if current_name is not None:
            views.append(
                SchemaView(
                    name=current_name,
                    comment=current_comment,
                    columns=tuple(current_columns),
                )
            )

    for row in rows:
        view_name = str(row[0])
        if view_name != current_name:
            flush()
            current_name = view_name
            current_comment = _optional_text(row[5])
            current_columns = []
        current_columns.append(
            SchemaColumn(
                name=str(row[1]),
                data_type=str(row[2]),
                not_null=bool(row[3]),
                comment=_optional_text(row[4]),
            )
        )
    flush()
    return SchemaSnapshot(views=tuple(views))


def _optional_text(value: Any) -> str | None:
    if value is None:
        return None
    text = " ".join(str(value).split())
    return text or None


def render_full_ddl(snapshot: SchemaSnapshot) -> str:
    """Render a stable full-DDL contract for the C0 prompt."""

    lines = [
        "-- themisQL full DDL for the curated analytics schema (C0 / full_ddl).",
        "-- Synthetic CREATE VIEW contracts list only the columns, types and comments",
        "-- visible to ask_readonly. Query only analytics.* objects shown below.",
        "",
    ]

    for view in snapshot.views:
        if view.comment:
            lines.append(f"-- analytics.{view.name}: {view.comment}")
        else:
            lines.append(f"-- analytics.{view.name}")
        lines.append(f"CREATE VIEW analytics.{view.name} (")
        for index, column in enumerate(view.columns):
            suffix = "," if index < len(view.columns) - 1 else ""
            not_null = " NOT NULL" if column.not_null else ""
            comment = f"  -- {column.comment}" if column.comment else ""
            lines.append(f"    {column.name} {column.data_type}{not_null}{suffix}{comment}")
        lines.append(");")
        lines.append("")

    return "\n".join(lines)


def schema_fingerprint(snapshot: SchemaSnapshot) -> str:
    """Return the SHA-256 hex digest of the rendered full DDL."""

    return hashlib.sha256(render_full_ddl(snapshot).encode("utf-8")).hexdigest()
