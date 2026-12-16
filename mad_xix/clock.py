"""Injectable time source + timer scheduling.

The engine only talks to a ``Scheduler``: ``now()`` for timestamps and ``call_later()`` for the
server-run clocks. Production uses ``AsyncioScheduler``; tests use ``ManualScheduler`` and call
``advance()`` to fire timers deterministically.
"""

from __future__ import annotations

import asyncio
import heapq
import itertools
import time
from collections.abc import Callable
from typing import Protocol


class TimerHandle(Protocol):
    def cancel(self) -> None: ...


class Scheduler(Protocol):
    def now(self) -> float:
        """Seconds since the epoch (wall clock, so clients can render countdowns)."""
        ...

    def call_later(self, delay: float, callback: Callable[[], None]) -> TimerHandle: ...


class AsyncioScheduler:
    """Timers on an asyncio loop; ``now()`` is wall-clock time.

    Pass ``loop`` explicitly, or construct/use it while the server's loop is running (e.g. in the
    app's startup hook). Restoring a snapshot arms timers immediately, so
    ``open_active_engine`` must run where a loop is available.
    """

    def __init__(self, loop: asyncio.AbstractEventLoop | None = None) -> None:
        if loop is None:
            try:
                loop = asyncio.get_running_loop()
            except RuntimeError:
                loop = None  # resolved on first call_later
        self._loop = loop

    def now(self) -> float:
        return time.time()

    def call_later(self, delay: float, callback: Callable[[], None]) -> TimerHandle:
        if self._loop is None:
            try:
                self._loop = asyncio.get_running_loop()
            except RuntimeError:
                raise RuntimeError(
                    "AsyncioScheduler has no event loop: pass loop=... or create the engine "
                    "inside the server's startup hook (while the loop is running)"
                ) from None
        return self._loop.call_later(delay, callback)


class _ManualHandle:
    def __init__(self) -> None:
        self.cancelled = False

    def cancel(self) -> None:
        self.cancelled = True


class ManualScheduler:
    """Deterministic fake clock for tests: time only moves when ``advance()`` is called."""

    def __init__(self, start: float = 1_000_000.0) -> None:
        self._now = start
        self._seq = itertools.count()
        self._queue: list[tuple[float, int, _ManualHandle, Callable[[], None]]] = []

    def now(self) -> float:
        return self._now

    def call_later(self, delay: float, callback: Callable[[], None]) -> TimerHandle:
        handle = _ManualHandle()
        heapq.heappush(self._queue, (self._now + delay, next(self._seq), handle, callback))
        return handle

    def pending(self) -> int:
        return sum(1 for _, _, h, _ in self._queue if not h.cancelled)

    def advance(self, seconds: float) -> None:
        """Move time forward, firing due callbacks in order (each sees its own due time)."""
        target = self._now + seconds
        while self._queue and self._queue[0][0] <= target:
            due, _, handle, cb = heapq.heappop(self._queue)
            if handle.cancelled:
                continue
            self._now = due
            cb()
        self._now = target
