"""The events of a simulated shift: what happens outside the robot, and when (ADR-0035).

An event is a name, a time and a small mapping: `alarm`, twelve minutes into the shift, from `cam_pump`. A site's
triggers turn events into missions (`sites.SiteTrigger`). In simulation the events come from a timeline file, so
that a shift can be run again and measured: events written with their time, and events drawn from the shift's seed.
One schema, strict like a site's: a key nobody declares is an error.

    events:
      - { at: 40s, name: alarm, data: { camera: cam_pump } }
    draw:
      - { name: alarm, count: 20, every: 15m, between: [5s, 90s], data: { camera: [cam_pump, cam_door] } }

A draw without `every` puts `count` events at times drawn between the two ends of `between` (default: the whole
shift). With `every` it puts one event in each of the first `count` periods, at a time drawn in that window of the
period: an alarm during each patrol of a schedule. A value of `data` given as a list is drawn from it.
"""

from __future__ import annotations

import random
from pathlib import Path
from typing import Annotated, Any

import yaml
from pydantic import BaseModel, Field, ValidationError, model_validator

from spingi.scenes import _lines, _Part
from spingi.sites import MAX_EVENT_KEYS, Duration, EventData, Name, Scalar

MAX_DRAWN = 10_000


class TimelineError(ValueError):
    """The file is not a timeline. `errors` has one line per problem."""

    def __init__(self, message: str, errors: list[str] | None = None) -> None:
        super().__init__(message)
        self.errors = errors if errors is not None else [message]


class ExternalEvent(BaseModel):
    """Something that happened outside the robot. Not `core.events.Event`, which is a line of a run's log."""

    id: str = Field(description="e1, e2, ... in order of time")
    name: str
    at_s: float = Field(description="shift time at which it happened")
    data: dict[str, Any] = Field(default_factory=dict)


class TimedEvent(_Part):
    at: Duration = Field(ge=0, description="shift time: 40s, 12.5m, 3600")
    name: Name
    data: EventData = Field(default_factory=dict)


class Draw(_Part):
    name: Name
    count: int = Field(ge=1, le=MAX_DRAWN)
    every: Annotated[Duration, Field(gt=0)] | None = Field(
        default=None, description="one event in each period of this length, instead of all in one window"
    )
    between: list[Duration] | None = Field(
        default=None, min_length=2, max_length=2, description="the window times are drawn in; default: all of it"
    )
    data: Annotated[dict[Name, Scalar | list[Scalar]], Field(max_length=MAX_EVENT_KEYS)] = Field(
        default_factory=dict, description="the event's data; a list is a choice, drawn for each event"
    )

    @model_validator(mode="after")
    def _a_window_that_exists(self) -> Draw:
        problems = []
        if self.between is not None:
            low, high = self.between
            if low < 0 or high < low:
                problems.append("between: two times, the first not after the second")
            elif self.every is not None and high > self.every:
                problems.append("between: with every, a window inside the period")
        problems += [f"data.{key}: a choice needs at least one value" for key, v in self.data.items() if v == []]
        if problems:
            raise ValueError("; ".join(problems))
        return self


class TimelineFile(_Part):
    events: list[TimedEvent] = Field(default_factory=list)
    draw: list[Draw] = Field(default_factory=list)


def timeline_events(timeline: TimelineFile, duration_s: float, seed: int = 0) -> list[ExternalEvent]:
    """The events of a shift of `duration_s`, in order of time: the written ones and, from `seed`, the drawn ones.
    The same timeline, duration and seed give the same events. One at or after the end of the shift is left out."""
    found: list[tuple[float, int, str, dict[str, Any]]] = []
    for event in timeline.events:
        found.append((event.at, len(found), event.name, dict(event.data)))
    for index, draw in enumerate(timeline.draw):
        rng = random.Random(f"spingi-timeline/{seed}/{index}")  # text seeds hash the same on every platform
        low, high = draw.between or (0.0, draw.every if draw.every is not None else duration_s)
        for k in range(draw.count):
            at = (k * draw.every if draw.every is not None else 0.0) + low + (high - low) * rng.random()
            data = {key: _pick(rng, value) for key, value in draw.data.items()}
            found.append((round(at, 3), len(found), draw.name, data))
    found = sorted(item for item in found if item[0] < duration_s)
    return [ExternalEvent(id=f"e{i}", name=name, at_s=at, data=data) for i, (at, _, name, data) in enumerate(found, 1)]


def _pick(rng: random.Random, value: Any) -> Any:
    return value[int(rng.random() * len(value))] if isinstance(value, list) else value


def timeline_errors(raw: Any) -> list[str]:
    """What is wrong with a timeline given as parsed YAML, one line per problem; empty when it is one."""
    if not isinstance(raw, dict):
        return ["a timeline is a mapping with events and draw"]
    try:
        TimelineFile.model_validate(raw)
    except ValidationError as exc:
        return _lines(exc)
    return []


def parse_timeline(raw: Any, source: str = "") -> TimelineFile:
    """A timeline from parsed YAML. Raises `TimelineError` with every problem, in one line."""
    errors = timeline_errors(raw)
    if errors:
        where = f" ({source})" if source else ""
        raise TimelineError(f"invalid timeline{where}: {'; '.join(errors)}", errors)
    return TimelineFile.model_validate(raw)


def load_timeline(path: Path | str) -> TimelineFile:
    try:
        raw = yaml.safe_load(Path(path).read_text(encoding="utf-8"))
    except yaml.YAMLError as exc:
        problem = " ".join(str(exc).split())
        raise TimelineError(
            f"invalid timeline ({path}): not valid YAML: {problem}", [f"not valid YAML: {problem}"]
        ) from exc
    return parse_timeline(raw, str(path))
