"""Events that reach a running shift from a program: the alarm a camera system raises now (ADR-0040).

A timeline (`spingi.timeline`) says in advance what will happen, so that a shift can be run again and measured. A
feed is the other source: a program outside the runtime posts each event when it happens, from any thread, and the
shift that listens takes it in at the next point where it looks, the end of a slice of a wait or between two steps.
The runtime opens no port: the program that owns the webhook, the camera bridge or the microphone posts here.

    feed = EventFeed()
    feed.post("alarm", camera="cam_east")    # from a webhook handler, in its own thread
    feed.read_lines(sys.stdin)               # or JSON lines: {"name": "alarm", "data": {"camera": "cam_east"}}
"""

from __future__ import annotations

import dataclasses
import json
import threading
from collections import deque
from collections.abc import Callable, Iterable
from typing import Any

from pydantic import Field, ValidationError

from spingi.scenes import _lines, _Part
from spingi.sites import MAX_EVENT_TEXT, EventData, Name


class Posted(_Part):
    """An event as a program gives it: a timeline's event without its time."""

    name: Name
    data: EventData = Field(default_factory=dict)


@dataclasses.dataclass(frozen=True)
class Arrival:
    name: str
    data: dict[str, Any]
    at_s: float | None  # the robot's time when it was posted; none before a shift listened


class EventFeed:
    """What a program posts for one shift at a time. Safe to post to from any thread."""

    def __init__(self) -> None:
        self.clock: Callable[[], float] | None = None  # set by the shift that listens: its time, in seconds
        self.closed = False
        self._lock = threading.Lock()
        self._arrivals: deque[Arrival] = deque()
        self._invalid: deque[tuple[str, str]] = deque()

    def post(self, name: str, /, **data: Any) -> None:
        """An event that happened now. Raises `ValueError` for one a site could not hold, or after `close`."""
        try:
            event = Posted.model_validate({"name": name, "data": data})
        except ValidationError as exc:
            raise ValueError(f"not an event: {'; '.join(_lines(exc))}") from exc
        self._put(event)

    def _put(self, event: Posted) -> None:
        with self._lock:
            if self.closed:
                raise ValueError("the feed is closed: nothing more can be posted")
            clock = self.clock
            self._arrivals.append(Arrival(event.name, dict(event.data), clock() if clock is not None else None))

    def read_lines(self, stream: Iterable[str]) -> threading.Thread:
        """Posts every JSON line of `stream` from a thread of its own. A line that is not an event stops nothing: it
        is kept with its reason for the shift's log. Blank lines are skipped. The end of the stream closes the feed."""

        def work() -> None:
            try:
                for line in stream:
                    self._line(line)
            finally:
                self.close()

        thread = threading.Thread(target=work, name="spingi-feed-lines", daemon=True)
        thread.start()
        return thread

    def _line(self, line: str) -> None:
        text = line.strip()
        if not text:
            return
        try:
            raw = json.loads(text)
            if not isinstance(raw, dict):
                raise ValueError("a line is a JSON object with name and data")
            self._put(Posted.model_validate(raw))
        except ValidationError as exc:  # a ValueError too: it goes first
            problem = "; ".join(_lines(exc))
        except ValueError as exc:
            problem = " ".join(str(exc).split())
        else:
            return
        with self._lock:
            self._invalid.append((text[:MAX_EVENT_TEXT], problem))

    def close(self) -> None:
        """Nothing more will arrive: a shift with nothing else to wait for ends."""
        with self._lock:
            self.closed = True

    def pending(self) -> bool:
        """Whether there is something to take: an event, or a line that was not one."""
        with self._lock:
            return bool(self._arrivals or self._invalid)

    def take(self) -> list[Arrival]:
        """The events posted since the last take, in order of arrival."""
        with self._lock:
            taken = list(self._arrivals)
            self._arrivals.clear()
        return taken

    def take_invalid(self) -> list[tuple[str, str]]:
        """The lines that were not events since the last take, each with its reason."""
        with self._lock:
            taken = list(self._invalid)
            self._invalid.clear()
        return taken
