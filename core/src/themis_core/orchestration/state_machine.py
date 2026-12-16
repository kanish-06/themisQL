"""Typed request-lifecycle state machine.

The transition table is intentionally explicit and small. Stage hooks decide
what happens inside a state; they may not invent states or skip validation.
Every accepted transition emits one :class:`TransitionEvent`.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from datetime import datetime
from enum import StrEnum

from themis_core.orchestration.events import (
    EventSink,
    TransitionEvent,
    utcnow,
)


class RunState(StrEnum):
    """Every non-terminal and terminal state in the request lifecycle."""

    RECEIVED = "received"
    TRIAGE = "triage"
    CONTEXT_BUILD = "context_build"
    GENERATE = "generate"
    VALIDATE = "validate"
    COST_CHECK = "cost_check"
    EXECUTE = "execute"
    PRESENT = "present"
    DONE = "done"
    DONE_WITH_WARNINGS = "done_with_warnings"
    NEEDS_CLARIFICATION = "needs_clarification"
    OUT_OF_SCOPE = "out_of_scope"
    REJECTED_UNSAFE = "rejected_unsafe"
    REJECTED_COST = "rejected_cost"
    FAILED_UNREPAIRABLE = "failed_unrepairable"


TERMINAL_STATES: frozenset[RunState] = frozenset(
    {
        RunState.DONE,
        RunState.DONE_WITH_WARNINGS,
        RunState.NEEDS_CLARIFICATION,
        RunState.OUT_OF_SCOPE,
        RunState.REJECTED_UNSAFE,
        RunState.REJECTED_COST,
        RunState.FAILED_UNREPAIRABLE,
    }
)


ALLOWED_TRANSITIONS: Mapping[RunState, frozenset[RunState]] = {
    RunState.RECEIVED: frozenset({RunState.TRIAGE}),
    RunState.TRIAGE: frozenset(
        {
            RunState.CONTEXT_BUILD,
            RunState.NEEDS_CLARIFICATION,
            RunState.OUT_OF_SCOPE,
            RunState.FAILED_UNREPAIRABLE,
        }
    ),
    RunState.CONTEXT_BUILD: frozenset(
        {
            RunState.GENERATE,
            RunState.OUT_OF_SCOPE,
            RunState.FAILED_UNREPAIRABLE,
        }
    ),
    RunState.GENERATE: frozenset(
        {
            RunState.GENERATE,
            RunState.VALIDATE,
            RunState.NEEDS_CLARIFICATION,
            RunState.OUT_OF_SCOPE,
            RunState.FAILED_UNREPAIRABLE,
        }
    ),
    RunState.VALIDATE: frozenset(
        {
            RunState.COST_CHECK,
            RunState.GENERATE,
            RunState.REJECTED_UNSAFE,
            RunState.FAILED_UNREPAIRABLE,
        }
    ),
    RunState.COST_CHECK: frozenset(
        {
            RunState.EXECUTE,
            RunState.GENERATE,
            RunState.REJECTED_COST,
            RunState.FAILED_UNREPAIRABLE,
        }
    ),
    RunState.EXECUTE: frozenset(
        {
            RunState.PRESENT,
            RunState.GENERATE,
            RunState.FAILED_UNREPAIRABLE,
        }
    ),
    RunState.PRESENT: frozenset(
        {
            RunState.DONE,
            RunState.DONE_WITH_WARNINGS,
            RunState.FAILED_UNREPAIRABLE,
        }
    ),
    **{state: frozenset() for state in TERMINAL_STATES},
}


class InvalidTransitionError(ValueError):
    """Raised when a caller tries to bypass the declared transition table."""


class StateMachine:
    """Ordered, event-emitting state machine for one request."""

    def __init__(
        self,
        request_id: str,
        *,
        sink: EventSink | None = None,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        if not request_id.strip():
            raise ValueError("request_id must not be empty")
        self._request_id = request_id
        self._state = RunState.RECEIVED
        self._seq = 0
        self._started = False
        self._events: list[TransitionEvent] = []
        self._sink = sink
        self._clock = clock or utcnow

    @property
    def request_id(self) -> str:
        return self._request_id

    @property
    def state(self) -> RunState:
        return self._state

    @property
    def seq(self) -> int:
        return self._seq

    @property
    def events(self) -> tuple[TransitionEvent, ...]:
        return tuple(self._events)

    @property
    def is_terminal(self) -> bool:
        return self._state in TERMINAL_STATES

    def start(self) -> TransitionEvent:
        """Emit the initial ``RECEIVED`` event exactly once."""

        if self._started:
            raise InvalidTransitionError("state machine has already started")
        self._started = True
        self._state = RunState.RECEIVED
        return self._emit(
            from_state=None,
            to_state=RunState.RECEIVED,
            attempt_number=None,
            detail="request received",
            security_event=False,
            payload={},
        )

    def transition(
        self,
        to_state: RunState,
        *,
        attempt_number: int | None = None,
        detail: str = "",
        security_event: bool = False,
        payload: dict[str, object] | None = None,
    ) -> TransitionEvent:
        """Move to ``to_state`` if the transition table allows it."""

        if not self._started:
            raise InvalidTransitionError("state machine must be started before transitioning")
        from_state = self._state
        allowed = ALLOWED_TRANSITIONS[from_state]
        if to_state not in allowed:
            raise InvalidTransitionError(
                f"invalid transition: {from_state.value} -> {to_state.value}"
            )
        self._state = to_state
        return self._emit(
            from_state=from_state,
            to_state=to_state,
            attempt_number=attempt_number,
            detail=detail,
            security_event=security_event,
            payload=payload or {},
        )

    def _emit(
        self,
        *,
        from_state: RunState | None,
        to_state: RunState,
        attempt_number: int | None,
        detail: str,
        security_event: bool,
        payload: dict[str, object],
    ) -> TransitionEvent:
        self._seq += 1
        event = TransitionEvent(
            request_id=self._request_id,
            seq=self._seq,
            from_state=from_state,
            to_state=to_state,
            occurred_at=self._clock(),
            attempt_number=attempt_number,
            detail=detail,
            security_event=security_event,
            payload=dict(payload),
        )
        self._events.append(event)
        if self._sink is not None:
            self._sink(event)
        return event
