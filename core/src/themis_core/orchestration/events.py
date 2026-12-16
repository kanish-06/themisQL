"""Structured orchestration transition events.

Events are deliberately transport-neutral. The same event object is written to
the append-only audit store and pushed into the API's SSE broker, so replay and
live streaming observe identical sequence numbers and payloads.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any, Protocol

if TYPE_CHECKING:
    from themis_core.orchestration.state_machine import RunState


@dataclass(frozen=True, slots=True)
class TransitionEvent:
    """One ordered state-machine transition or stage-level event."""

    request_id: str
    seq: int
    from_state: RunState | None
    to_state: RunState
    occurred_at: datetime
    attempt_number: int | None = None
    detail: str = ""
    security_event: bool = False
    payload: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        """Return a JSON-ready representation for audit storage and SSE."""

        return {
            "request_id": self.request_id,
            "seq": self.seq,
            "from_state": self.from_state.value if self.from_state is not None else None,
            "to_state": self.to_state.value,
            "occurred_at": self.occurred_at.isoformat(),
            "attempt_number": self.attempt_number,
            "detail": self.detail,
            "security_event": self.security_event,
            "payload": dict(self.payload),
        }


class EventSink(Protocol):
    """A callback that receives every transition event."""

    def __call__(self, event: TransitionEvent) -> None: ...


class NullEventSink:
    """Event sink used when no live consumer is attached."""

    def __call__(self, event: TransitionEvent) -> None:
        return None


class RecordingEventSink:
    """In-memory sink for tests, replay assembly and API fan-out adapters."""

    def __init__(self) -> None:
        self.events: list[TransitionEvent] = []

    def __call__(self, event: TransitionEvent) -> None:
        self.events.append(event)


def utcnow() -> datetime:
    """Return the current timezone-aware UTC timestamp."""

    return datetime.now(UTC)
