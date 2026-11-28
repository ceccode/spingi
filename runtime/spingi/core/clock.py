"""Implementations of the Clock port: wall-clock time for real robots, stepped time for simulated ones."""

from __future__ import annotations

import asyncio
import time
from collections.abc import Callable


class WallClock:
    def now(self) -> float:
        return time.monotonic()

    async def sleep(self, seconds: float) -> None:
        await asyncio.sleep(seconds)


class SteppedClock:
    """Simulated time, read from `now` and moved by whoever owns it, which calls `advance` after every step: `sleep`
    returns once the time has moved far enough. Nothing passes while nobody moves it, and waiting costs nothing."""

    def __init__(self, now: Callable[[], float]) -> None:
        self._now = now
        self._advanced = asyncio.Event()

    def now(self) -> float:
        return self._now()

    def advance(self) -> None:
        """Wakes whoever sleeps on this clock, to look at the time again."""
        self._advanced.set()
        self._advanced = asyncio.Event()

    async def sleep(self, seconds: float) -> None:
        target = self._now() + seconds
        while self._now() < target - 1e-9:
            await self._advanced.wait()
