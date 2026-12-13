"""The event bus: what a client that falls behind gets."""

from __future__ import annotations

import asyncio

from cadwatch.events import CLOSED, LOG_RESERVE, QUEUE_MAX, EventBus


def drain(queue: asyncio.Queue) -> list:
    return [queue.get_nowait() for _ in range(queue.qsize())]


def test_a_slow_client_skips_log_lines_but_gets_every_other_event():
    async def main():
        bus = EventBus()
        slow, fast = bus.subscribe(), bus.subscribe()
        fast_lines = []
        for i in range(2 * QUEUE_MAX):
            bus.publish("build_log", {"line": i})
            fast_lines += [e[2]["line"] for e in drain(fast)]
        bus.publish("snapshot", {"seq": 1})
        bus.publish("status", {"status": "idle"})
        return drain(slow), fast_lines

    seen, fast_lines = asyncio.run(main())
    assert fast_lines == list(range(2 * QUEUE_MAX))  # a client that keeps up misses nothing
    assert CLOSED not in seen
    lines = [e[2]["line"] for e in seen if e[1] == "build_log"]
    assert lines == list(range(QUEUE_MAX - LOG_RESERVE))
    assert [e[1] for e in seen[len(lines) :]] == ["snapshot", "status"]


def test_a_client_too_slow_for_the_other_events_is_still_dropped():
    async def main():
        bus = EventBus()
        slow = bus.subscribe()
        for i in range(2 * QUEUE_MAX):
            bus.publish("build_log", {"line": i})
        for _ in range(LOG_RESERVE):
            bus.publish("status", {})
        assert slow.full() and slow.get_nowait()[1] == "build_log"  # still subscribed
        bus.publish("status", {})
        bus.publish("status", {})  # fills the queue again: dropped
        assert drain(slow) == [CLOSED]
        bus.publish("status", {})
        assert slow.empty()

    asyncio.run(main())
