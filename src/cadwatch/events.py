"""Fan-out of server events to SSE clients, each with its own bounded queue."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Callable

QUEUE_MAX = 2000  # events a client may fall behind before it is dropped
LOG_RESERVE = 100  # queue slots build_log lines leave free for the events a client must get
CLOSED = None  # queue sentinel: the stream is over


class EventBus:
    def __init__(self) -> None:
        self._id = 0
        self._closed = False
        self._subscribers: set[asyncio.Queue] = set()
        # called as fn(id, name, data) for every event; the fixture recorder uses this
        self.listeners: list[Callable[[int, str, dict], None]] = []

    def next_id(self) -> int:
        self._id += 1
        return self._id

    def subscribe(self) -> asyncio.Queue:
        queue: asyncio.Queue = asyncio.Queue(maxsize=QUEUE_MAX)
        if self._closed:  # connected during shutdown: its stream ends at once
            queue.put_nowait(CLOSED)
        else:
            self._subscribers.add(queue)
        return queue

    def unsubscribe(self, queue: asyncio.Queue) -> None:
        self._subscribers.discard(queue)

    def publish(self, name: str, data: dict) -> None:
        event = (self.next_id(), name, data)
        for listener in self.listeners:
            listener(*event)
        for queue in list(self._subscribers):
            if name == "build_log" and queue.qsize() >= queue.maxsize - LOG_RESERVE:
                continue  # skipped, not dropped: the whole log is at /api/snapshots/{seq}/log
            if queue.full():
                # Too slow to keep up: end its stream. The client reconnects and resyncs over HTTP.
                self._drop(queue)
            else:
                queue.put_nowait(event)

    def close(self) -> None:
        """End every stream, so open SSE connections don't hold up shutdown."""
        self._closed = True
        for queue in list(self._subscribers):
            self._drop(queue)

    def _drop(self, queue: asyncio.Queue) -> None:
        self._subscribers.discard(queue)
        while not queue.empty():
            queue.get_nowait()
        queue.put_nowait(CLOSED)


def format_sse(event_id: int, name: str, data: dict) -> str:
    return f"event: {name}\ndata: {json.dumps(data, separators=(',', ':'))}\nid: {event_id}\n\n"
