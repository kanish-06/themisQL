"""SSE event streaming for the themisQL API.

Provides helpers for formatting Server-Sent Events and a lightweight in-process
broker for live event fan-out. The same event objects are written to the
append-only audit store and pushed to the broker, so replay and live streaming
observe identical sequence numbers and payloads.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import queue
import threading
from collections.abc import AsyncGenerator, Callable
from dataclasses import dataclass
from typing import Any

from themis_core.orchestration.audit import AuditStore
from themis_core.orchestration.events import TransitionEvent
from themis_core.orchestration.state_machine import RunState


def format_sse(event: TransitionEvent) -> str:
    """Format a transition event as a Server-Sent Event frame."""
    data = json.dumps(event.to_dict(), separators=(",", ":"))
    return f"id: {event.seq}\nevent: transition\ndata: {data}\n\n"


def format_sse_result(request_id: str, payload: dict[str, Any]) -> str:
    """Format a terminal result as a Server-Sent Event frame."""
    data = json.dumps(payload, separators=(",", ":"))
    return f"id: result\nevent: result\ndata: {data}\n\n"


def format_sse_error(request_id: str, code: str, message: str) -> str:
    """Format an error as a Server-Sent Event frame."""
    data = json.dumps({"code": code, "message": message}, separators=(",", ":"))
    return f"event: error\ndata: {data}\n\n"


def format_sse_keepalive() -> str:
    """Format a keep-alive comment line."""
    return ": keep-alive\n\n"


@dataclass
class _StreamItem:
    """Internal item for the event broker queue."""

    event: TransitionEvent | None = None
    result: dict[str, Any] | None = None
    error: tuple[str, str] | None = None
    done: bool = False


class EventBroker:
    """Thread-safe in-process event broker for SSE streaming.

    The orchestrator publishes events to this broker during execution. The
    `/ask/stream` endpoint consumes them via an async generator, and the
    `GET /ask/{request_id}/events` endpoint can also tail live events through
    the broker after replaying persisted history.
    """

    def __init__(self) -> None:
        self._queue: queue.Queue[_StreamItem] = queue.Queue()
        self._finished = threading.Event()
        self._terminal_state: RunState | None = None

    def publish(self, event: TransitionEvent) -> None:
        """Publish a transition event to all subscribers."""
        self._queue.put(_StreamItem(event=event))

    def publish_result(self, result: dict[str, Any]) -> None:
        """Publish the final result payload."""
        self._queue.put(_StreamItem(result=result))

    def publish_error(self, code: str, message: str) -> None:
        """Publish an error and mark the stream as done."""
        self._queue.put(_StreamItem(error=(code, message), done=True))
        self._finished.set()

    def finish(self, terminal_state: RunState) -> None:
        """Mark the stream as finished with a terminal state."""
        self._terminal_state = terminal_state
        self._queue.put(_StreamItem(done=True))
        self._finished.set()

    def is_finished(self) -> bool:
        return self._finished.is_set()

    def terminal_state(self) -> RunState | None:
        return self._terminal_state

    async def stream(self, timeout: float = 0.5) -> AsyncGenerator[str, None]:
        """Yield SSE frames until the stream is finished."""
        while True:
            if self._finished.is_set():
                # Drain any remaining items
                while not self._queue.empty():
                    item = self._queue.get_nowait()
                    if item.event is not None:
                        yield format_sse(item.event)
                    elif item.result is not None:
                        yield format_sse_result("", item.result)
                    elif item.error is not None:
                        yield format_sse_error("", item.error[0], item.error[1])
                break

            try:
                item = await asyncio.to_thread(self._queue.get, True, timeout)
            except queue.Empty:
                yield format_sse_keepalive()
                continue

            if item.event is not None:
                yield format_sse(item.event)
            elif item.result is not None:
                yield format_sse_result("", item.result)
            elif item.error is not None:
                yield format_sse_error("", item.error[0], item.error[1])
            elif item.done:
                break


async def stream_persisted_events(
    audit_store: AuditStore,
    request_id: str,
    *,
    after_seq: int = 0,
    poll_interval: float = 0.1,
    max_wait_seconds: float = 300.0,
) -> AsyncGenerator[str, None]:
    """Replay persisted events from the audit store, then tail new ones.

    First yields all events with ``seq > after_seq`` from the store. If the
    request is already terminal, closes the stream. Otherwise, polls the
    store for new events until a terminal outcome is observed or the max
    wait time is exceeded.
    """

    start_time = asyncio.get_event_loop().time()

    # Replay persisted events
    record = await asyncio.to_thread(audit_store.get, request_id)
    if record is None:
        # Unknown request - yield 404-like error frame
        yield format_sse_error(request_id, "not_found", "request not found in audit store")
        return

    for event in record.events:
        if event.seq > after_seq:
            yield format_sse(event)

    if record.outcome is not None:
        # Already terminal - emit the same typed result frame as live SSE.
        from .serialization import audit_record_to_ask_response

        terminal_response = audit_record_to_ask_response(record)
        yield format_sse_result(request_id, terminal_response.model_dump(mode="json"))
        return

    # Tail live events
    last_seq = record.events[-1].seq if record.events else 0
    while True:
        if asyncio.get_event_loop().time() - start_time > max_wait_seconds:
            yield format_sse_error(request_id, "timeout", "max wait time exceeded")
            return

        await asyncio.sleep(poll_interval)
        record = await asyncio.to_thread(audit_store.get, request_id)
        if record is None:
            yield format_sse_error(request_id, "not_found", "request disappeared from audit store")
            return

        new_events = [e for e in record.events if e.seq > last_seq]
        for event in new_events:
            yield format_sse(event)
        last_seq = record.events[-1].seq if record.events else last_seq

        if record.outcome is not None:
            from .serialization import audit_record_to_ask_response

            terminal_response = audit_record_to_ask_response(record)
            yield format_sse_result(request_id, terminal_response.model_dump(mode="json"))
            break


async def stream_execution(
    broker: EventBroker,
    run_fn: Callable[[], None],
    *,
    poll_interval: float = 0.05,
) -> AsyncGenerator[str, None]:
    """Run the execution in a background thread and stream events from the broker."""
    loop = asyncio.get_event_loop()
    task = loop.run_in_executor(None, run_fn)

    while not task.done():
        # Drain broker queue
        while not broker._queue.empty():
            item = broker._queue.get_nowait()
            if item.event is not None:
                yield format_sse(item.event)
            elif item.result is not None:
                yield format_sse_result("", item.result)
            elif item.error is not None:
                yield format_sse_error("", item.error[0], item.error[1])
            elif item.done:
                task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await task
                return

        await asyncio.sleep(poll_interval)

    # Task completed - drain any remaining items
    while not broker._queue.empty():
        item = broker._queue.get_nowait()
        if item.event is not None:
            yield format_sse(item.event)
        elif item.result is not None:
            yield format_sse_result("", item.result)
        elif item.error is not None:
            yield format_sse_error("", item.error[0], item.error[1])
        elif item.done:
            break
