"""Real app-db + target-db checks for the M3 append-only audit store."""

from __future__ import annotations

from datetime import UTC, datetime
from uuid import uuid4

import psycopg
import pytest
from integration_support import AppDb, SeededTargetDb
from themis_api.migrations import apply_migrations
from themis_core.guardrails import ValidatedSQL, validate_sql
from themis_core.orchestration.attempts import AttemptRecord
from themis_core.orchestration.audit import (
    AuditOutcomeRecord,
    AuditRequestRecord,
    PostgresAuditStore,
)
from themis_core.orchestration.events import utcnow
from themis_core.orchestration.failures import FailureClass
from themis_core.orchestration.replay import replay_record
from themis_core.orchestration.state_machine import RunState, StateMachine
from themis_core.role_settings import load_statement_timeout
from themis_core.schema import introspect_analytics, schema_fingerprint

pytestmark = pytest.mark.integration


def _persist_request(
    store: PostgresAuditStore,
    *,
    target_dsn: str,
    question: str = "How many orders are there?",
) -> tuple[str, ValidatedSQL]:
    request_id = str(uuid4())
    snapshot = introspect_analytics(target_dsn)
    validated = validate_sql(
        "SELECT count(*) AS order_count FROM analytics.orders",
        snapshot,
        max_rows=10,
    )
    request = AuditRequestRecord(
        request_id=request_id,
        question=question,
        config={"schema_mode": "full_ddl", "repair": True, "cost_gate": False},
        schema_mode="full_ddl",
        schema_fingerprint=schema_fingerprint(snapshot),
        prompt_hash="a" * 64,
        model="integration-model",
        base_url_host="llm.example",
        statement_timeout="3s",
        max_rows=10,
        created_at=datetime(2026, 12, 16, tzinfo=UTC),
    )
    store.start_request(request)

    machine = StateMachine(request_id, sink=store.record_event)
    machine.start()
    for state in (
        RunState.TRIAGE,
        RunState.CONTEXT_BUILD,
        RunState.GENERATE,
        RunState.VALIDATE,
        RunState.COST_CHECK,
        RunState.EXECUTE,
        RunState.PRESENT,
        RunState.DONE,
    ):
        machine.transition(state)

    store.record_attempt(
        AttemptRecord(
            request_id=request_id,
            attempt_number=1,
            prompt_hash="b" * 64,
            raw_sql="SELECT missing_col FROM analytics.orders",
            failure_class=FailureClass.UNKNOWN_IDENTIFIER,
            sanitized_error='column "missing_col" does not exist',
            guardrail_report={"checks": [], "rewrites": []},
            latency_ms=12.5,
            prompt_tokens=100,
            completion_tokens=20,
            sql_fingerprint="c" * 64,
            created_at=utcnow(),
        )
    )
    store.record_attempt(
        AttemptRecord(
            request_id=request_id,
            attempt_number=2,
            prompt_hash="d" * 64,
            raw_sql="SELECT count(*) FROM analytics.orders",
            validated_sql=validated.sql,
            guardrail_report=validated.report.to_dict(),
            latency_ms=9.5,
            prompt_tokens=120,
            completion_tokens=25,
            sql_fingerprint="e" * 64,
            created_at=utcnow(),
        )
    )
    store.finish_request(
        AuditOutcomeRecord(
            request_id=request_id,
            terminal_state=RunState.DONE,
            status="answered",
            warnings=(),
            total_latency_ms=22.0,
            llm_latency_ms=15.0,
            execution_latency_ms=7.0,
            row_count=1,
            truncated=False,
            columns=("order_count",),
            completed_at=utcnow(),
        )
    )
    return request_id, validated


def test_migrations_are_idempotent_and_attempts_have_token_columns(
    app_db: AppDb,
) -> None:
    applied = apply_migrations(app_db.dsn)
    apply_migrations(app_db.dsn)

    assert "001_audit.sql" in applied
    with psycopg.connect(app_db.dsn, autocommit=True) as connection:
        assert connection.execute(
            "SELECT count(*) FROM public.schema_migrations WHERE version = '001_audit'"
        ).fetchone() == (1,)
        columns = {
            row[0]
            for row in connection.execute(
                """
                SELECT column_name
                FROM information_schema.columns
                WHERE table_schema = 'audit' AND table_name = 'attempts'
                """
            ).fetchall()
        }
    assert {"prompt_tokens", "completion_tokens"} <= columns


def test_audit_persistence_ordering_and_replay(
    app_db: AppDb,
    seeded_target_db: SeededTargetDb,
) -> None:
    store = PostgresAuditStore(app_db.dsn)
    request_id, validated = _persist_request(
        store,
        target_dsn=seeded_target_db.readonly_dsn,
    )

    record = store.get(request_id)
    assert record is not None
    assert record.request.request_id == request_id
    assert record.outcome is not None
    assert record.outcome.terminal_state is RunState.DONE
    assert [event.seq for event in record.events] == list(range(1, 10))
    assert [event.to_state for event in record.events] == [
        RunState.RECEIVED,
        RunState.TRIAGE,
        RunState.CONTEXT_BUILD,
        RunState.GENERATE,
        RunState.VALIDATE,
        RunState.COST_CHECK,
        RunState.EXECUTE,
        RunState.PRESENT,
        RunState.DONE,
    ]
    assert len(record.attempts) == 2
    assert record.attempts[0].failure_class is FailureClass.UNKNOWN_IDENTIFIER
    assert record.attempts[0].prompt_tokens == 100
    assert record.attempts[0].completion_tokens == 20
    assert record.attempts[1].validated_sql is not None
    assert record.attempts[1].prompt_tokens == 120
    assert record.security_events == ()
    assert store.list_events(request_id) == record.events

    replay = replay_record(
        record,
        target_database_url=seeded_target_db.readonly_dsn,
        statement_timeout=load_statement_timeout(),
    )

    assert replay.replayed is True
    assert replay.columns == ("order_count",)
    assert replay.rows == ((45_964,),)
    assert replay.truncated is False
    assert replay.schema_fingerprint_matches is True
    assert replay.validated_sql == validated.sql


@pytest.mark.parametrize(
    ("table", "column", "value"),
    [
        ("audit.requests", "question", "'changed'"),
        ("audit.events", "detail", "'changed'"),
        ("audit.attempts", "prompt_hash", "'changed'"),
        ("audit.outcomes", "status", "'changed'"),
    ],
)
def test_audit_tables_reject_update_and_delete(
    app_db: AppDb,
    seeded_target_db: SeededTargetDb,
    table: str,
    column: str,
    value: str,
) -> None:
    store = PostgresAuditStore(app_db.dsn)
    request_id, _ = _persist_request(
        store,
        target_dsn=seeded_target_db.readonly_dsn,
        question=f"append-only probe for {table}",
    )

    with psycopg.connect(app_db.dsn, autocommit=True) as connection:
        with pytest.raises(psycopg.Error) as update_error:
            connection.execute(
                f"UPDATE {table} SET {column} = {value} WHERE request_id = %s",  # noqa: S608
                (request_id,),
            )
        assert update_error.value.sqlstate == "55000"

        with pytest.raises(psycopg.Error) as delete_error:
            connection.execute(
                f"DELETE FROM {table} WHERE request_id = %s",  # noqa: S608
                (request_id,),
            )
        assert delete_error.value.sqlstate == "55000"
