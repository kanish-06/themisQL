from datetime import UTC, datetime

import pytest
from themis_core.orchestration import (
    TERMINAL_STATES,
    InvalidTransitionError,
    RecordingEventSink,
    RunState,
    StateMachine,
)

_CLOCK = datetime(2026, 12, 16, 12, 0, tzinfo=UTC)


def _machine() -> tuple[StateMachine, RecordingEventSink]:
    sink = RecordingEventSink()
    return StateMachine("request-1", sink=sink, clock=lambda: _CLOCK), sink


def test_happy_path_emits_one_event_per_transition() -> None:
    machine, sink = _machine()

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

    assert machine.state is RunState.DONE
    assert machine.is_terminal is True
    assert [event.to_state for event in machine.events] == [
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
    assert [event.seq for event in machine.events] == list(range(1, 10))
    assert machine.events[0].from_state is None
    assert machine.events[1].from_state is RunState.RECEIVED
    assert sink.events == list(machine.events)
    assert all(event.occurred_at == _CLOCK for event in machine.events)


@pytest.mark.parametrize("terminal", sorted(TERMINAL_STATES, key=str))
def test_terminal_states_allow_no_outgoing_transition(terminal: RunState) -> None:
    machine = StateMachine("request-1")
    machine.start()
    path = _path_to(terminal)
    for state in path:
        machine.transition(state)

    assert machine.state is terminal
    assert machine.is_terminal is True
    with pytest.raises(InvalidTransitionError, match="invalid transition"):
        machine.transition(RunState.GENERATE)


def test_invalid_transition_is_rejected_without_changing_state() -> None:
    machine = StateMachine("request-1")
    machine.start()

    with pytest.raises(InvalidTransitionError, match="received -> validate"):
        machine.transition(RunState.VALIDATE)

    assert machine.state is RunState.RECEIVED
    assert machine.seq == 1


def test_transition_before_start_is_rejected() -> None:
    machine = StateMachine("request-1")

    with pytest.raises(InvalidTransitionError, match="started"):
        machine.transition(RunState.TRIAGE)


def test_start_is_idempotent_only_once() -> None:
    machine = StateMachine("request-1")
    machine.start()

    with pytest.raises(InvalidTransitionError, match="already started"):
        machine.start()


def test_security_event_and_attempt_metadata_are_preserved() -> None:
    machine = StateMachine("request-1")
    machine.start()
    machine.transition(RunState.TRIAGE)
    machine.transition(RunState.CONTEXT_BUILD)
    machine.transition(RunState.GENERATE)
    machine.transition(RunState.VALIDATE)
    event = machine.transition(
        RunState.REJECTED_UNSAFE,
        attempt_number=1,
        detail="forbidden function: pg_sleep",
        security_event=True,
        payload={"error_code": "forbidden_function"},
    )

    assert event.security_event is True
    assert event.attempt_number == 1
    assert event.payload == {"error_code": "forbidden_function"}
    assert event.to_dict()["security_event"] is True


def _path_to(terminal: RunState) -> tuple[RunState, ...]:
    """Return the shortest declared path from RECEIVED to a terminal state."""

    predecessors: dict[RunState, RunState] = {
        RunState.TRIAGE: RunState.RECEIVED,
        RunState.CONTEXT_BUILD: RunState.TRIAGE,
        RunState.GENERATE: RunState.CONTEXT_BUILD,
        RunState.VALIDATE: RunState.GENERATE,
        RunState.COST_CHECK: RunState.VALIDATE,
        RunState.EXECUTE: RunState.COST_CHECK,
        RunState.PRESENT: RunState.EXECUTE,
        RunState.DONE: RunState.PRESENT,
        RunState.DONE_WITH_WARNINGS: RunState.PRESENT,
        RunState.NEEDS_CLARIFICATION: RunState.GENERATE,
        RunState.OUT_OF_SCOPE: RunState.TRIAGE,
        RunState.REJECTED_UNSAFE: RunState.VALIDATE,
        RunState.REJECTED_COST: RunState.COST_CHECK,
        RunState.FAILED_UNREPAIRABLE: RunState.GENERATE,
    }
    path: list[RunState] = [terminal]
    current = terminal
    while current is not RunState.RECEIVED:
        current = predecessors[current]
        if current is not RunState.RECEIVED:
            path.append(current)
    path.reverse()
    return tuple(path)
