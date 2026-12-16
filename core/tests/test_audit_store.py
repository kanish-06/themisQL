from datetime import UTC, datetime

import pytest
from themis_core.orchestration.attempts import AttemptRecord
from themis_core.orchestration.audit import (
    AuditOutcomeRecord,
    AuditRecord,
    AuditRequestRecord,
    NullAuditStore,
)
from themis_core.orchestration.events import TransitionEvent
from themis_core.orchestration.replay import replay_record
from themis_core.orchestration.state_machine import RunState


def _request(request_id: str = "00000000-0000-0000-0000-000000000001") -> AuditRequestRecord:
    return AuditRequestRecord(
        request_id=request_id,
        question="How many orders are there?",
        config={"schema_mode": "full_ddl", "repair": False, "cost_gate": False},
        schema_mode="full_ddl",
        schema_fingerprint="f" * 64,
        prompt_hash="p" * 64,
        model="test-model",
        base_url_host="llm.example",
        statement_timeout="3s",
        max_rows=200,
        created_at=datetime(2026, 12, 16, tzinfo=UTC),
    )


def test_null_audit_store_is_a_noop() -> None:
    request = _request()
    store = NullAuditStore()

    store.start_request(request)
    store.record_event(_event(request.request_id))
    store.record_attempt(_attempt(request.request_id))
    store.finish_request(_outcome(request.request_id))

    assert store.get("missing") is None
    assert store.list_events("missing") == ()


def test_attempt_record_rejects_invalid_token_counts() -> None:
    with pytest.raises(ValueError, match="prompt_tokens"):
        AttemptRecord(
            request_id="r",
            attempt_number=1,
            prompt_hash="p",
            raw_sql="SELECT 1",
            prompt_tokens=-1,
        )
    with pytest.raises(ValueError, match="completion_tokens"):
        AttemptRecord(
            request_id="r",
            attempt_number=1,
            prompt_hash="p",
            raw_sql="SELECT 1",
            completion_tokens=-1,
        )


def test_attempt_record_keeps_future_token_columns_nullable() -> None:
    attempt = _attempt(_request().request_id)

    assert attempt.prompt_tokens == 10
    assert attempt.completion_tokens == 20


def test_explain_summary_fields_are_optional_and_preserved() -> None:
    summary = {"plan_digest": "d" * 64, "root_total_cost": 12.5}
    attempt = AttemptRecord(
        request_id="r",
        attempt_number=1,
        prompt_hash="p",
        raw_sql="SELECT 1",
        explain_summary=summary,
    )
    outcome = AuditOutcomeRecord(
        request_id="r",
        terminal_state=RunState.DONE,
        status="answered",
        explain_summary=summary,
    )

    assert attempt.explain_summary == summary
    assert outcome.explain_summary == summary
    assert _attempt("r").explain_summary is None
    assert _outcome("r").explain_summary is None


def test_replay_without_validated_sql_is_inspectable_but_not_replayable() -> None:
    request = _request()
    record = AuditRecord(
        request=request,
        events=(),
        attempts=(
            AttemptRecord(
                request_id=request.request_id,
                attempt_number=1,
                prompt_hash="p",
                raw_sql="SELECT missing FROM analytics.orders",
            ),
        ),
        outcome=None,
    )

    result = replay_record(record, target_database_url="postgresql://unused/db")

    assert result.replayed is False
    assert result.reason == "no validated SQL was recorded"


def _attempt(request_id: str) -> AttemptRecord:
    return AttemptRecord(
        request_id=request_id,
        attempt_number=1,
        prompt_hash="p" * 64,
        raw_sql="SELECT count(*) FROM analytics.orders",
        validated_sql="SELECT count(*) FROM analytics.orders LIMIT 200",
        prompt_tokens=10,
        completion_tokens=20,
    )


def _event(request_id: str) -> TransitionEvent:
    return TransitionEvent(
        request_id=request_id,
        seq=1,
        from_state=None,
        to_state=RunState.RECEIVED,
        occurred_at=datetime(2026, 12, 16, tzinfo=UTC),
    )


def _outcome(request_id: str) -> AuditOutcomeRecord:
    return AuditOutcomeRecord(
        request_id=request_id,
        terminal_state=RunState.DONE,
        status="answered",
        completed_at=datetime(2026, 12, 16, tzinfo=UTC),
    )
