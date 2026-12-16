"""Sites as data: the file a shift is described in (ADR-0032).

A site names the scene, the robot, the dock it charges on, the missions it may run and the triggers that put them in
its queue: a schedule (`every`), or an event from outside the robot (`on`, ADR-0035). One schema, strict like a
scene's (ADR-0028): a key nobody declares is an error, a number is a finite number. Scenes and plans are named as on
the command line: a file, a file of the working folder's `scenes/` or `plans/`, or a sample. Whether the scene, the
plans and the dock make a shift that can run is `shift.check_site`.

    scene: yard_outdoor
    robot: go2
    dock: dock
    missions:
      patrol:     { plan: yard_patrol, priority: 1 }
      check_pump: { plan: check_pump, priority: 5 }
    triggers:
      - { every: 15m, mission: patrol }
      - { on: alarm, where: { camera: cam_pump }, mission: check_pump }
"""

from __future__ import annotations

import math
import re
from collections.abc import Mapping
from pathlib import Path
from typing import Annotated, Any

import yaml
from pydantic import (
    AfterValidator,
    BeforeValidator,
    ConfigDict,
    Field,
    ValidationError,
    WithJsonSchema,
    field_validator,
    model_validator,
)

from spingi.core.types import NAME_PATTERN
from spingi.robots import DEFAULT_ROBOT, PROFILES
from spingi.scenes import _lines, _Part

MIN_FLOOR_PCT = 10.0  # navigate refuses to start under 10 %: a floor below it would be one the robot cannot keep
MAX_EVENT_KEYS = 16  # an event carries a small mapping: who raised it and where, not a payload
MAX_EVENT_TEXT = 200
_DURATION = re.compile(r"^\s*(\d+(?:\.\d+)?)\s*(s|m|h)?\s*$")  # no unit: seconds, as `--for 3600` arrives as text
_UNIT_S = {"s": 1.0, "m": 60.0, "h": 3600.0}


def seconds(value: Any) -> float:
    """A duration as seconds: a number of seconds, or text such as `90s`, `15m`, `8h`."""
    if isinstance(value, bool):
        raise ValueError("a duration is a number of seconds or text such as 90s, 15m, 8h")
    if isinstance(value, int | float):
        return float(value)
    match = _DURATION.match(value) if isinstance(value, str) else None
    if match is None:
        raise ValueError(f"{value!r} is not a duration: a number of seconds or text such as 90s, 15m, 8h")
    return float(match.group(1)) * _UNIT_S[match.group(2) or "s"]


Name = Annotated[str, Field(pattern=NAME_PATTERN)]
Ref = Annotated[str, Field(min_length=1, description="a file, or a name of the working folder or of the samples")]
Duration = Annotated[
    float,
    BeforeValidator(seconds),
    WithJsonSchema({"anyOf": [{"type": "number", "minimum": 0}, {"type": "string", "pattern": _DURATION.pattern}]}),
]


def _scalar(value: Any) -> Any:
    if isinstance(value, str) and len(value) <= MAX_EVENT_TEXT:
        return value
    if isinstance(value, int | float) and math.isfinite(value):  # true and false are numbers to Python
        return value
    raise ValueError(f"a value of an event is text of at most {MAX_EVENT_TEXT} characters, a number, true or false")


Scalar = Annotated[Any, AfterValidator(_scalar), WithJsonSchema({"type": ["string", "number", "boolean"]})]
EventData = Annotated[dict[Name, Scalar], Field(max_length=MAX_EVENT_KEYS)]


class SiteError(ValueError):
    """The site file contains something a site cannot hold, or describes a shift that cannot run. `errors` has one
    line per problem."""

    def __init__(self, message: str, errors: list[str] | None = None) -> None:
        super().__init__(message)
        self.errors = errors if errors is not None else [message]


class SiteMission(_Part):
    plan: Ref
    priority: int = Field(default=0, ge=0, le=100, description="higher first, when several are waiting")


class SiteTrigger(_Part):
    """What puts a mission in the queue: a schedule (`every`, `first`) or an event (`on`, `where`)."""

    model_config = ConfigDict(json_schema_extra={"oneOf": [{"required": ["every"]}, {"required": ["on"]}]})

    mission: Name
    every: Annotated[Duration, Field(gt=0)] | None = Field(default=None, description="how often the mission is due")
    first: Duration = Field(default=0.0, ge=0, description="with every: when it is first due, from the shift's start")
    on: Name | None = Field(default=None, description="the name of the event that makes the mission due: alarm")
    where: EventData = Field(default_factory=dict, description="with on: what the event's data must hold, key by key")

    @model_validator(mode="before")
    @classmethod
    def _on_is_a_word(cls, data: Any) -> Any:
        """YAML 1.1, which PyYAML reads, takes a bare `on` for the boolean true: the key arrives as `True`."""
        if isinstance(data, dict) and True in data and "on" not in data:
            return {("on" if key is True else key): value for key, value in data.items()}
        return data

    @model_validator(mode="after")
    def _a_schedule_or_an_event(self) -> SiteTrigger:
        problems = []
        if (self.every is None) == (self.on is None):
            problems.append("a trigger has every (a schedule) or on (an event), one of the two")
        elif self.every is None and "first" in self.model_fields_set:
            problems.append("first goes with every: an event has no schedule")
        elif self.on is None and self.where:
            problems.append("where goes with on: a schedule has no event to match")
        if problems:
            raise ValueError("; ".join(problems))
        return self

    def matches(self, name: str, data: Mapping[str, Any]) -> bool:
        """Whether an event is one this trigger waits for: its name, and every key of `where` equal in its data."""
        return self.on == name and all(_same(data.get(key), value) for key, value in self.where.items())


class SiteBattery(_Part):
    floor_pct: float = Field(
        default=20.0, ge=MIN_FLOOR_PCT, le=90.0, description="a mission starts only if the battery stays above this"
    )


class SiteFile(_Part):
    scene: Ref
    robot: str = Field(default=DEFAULT_ROBOT, description=f"a robot profile: {', '.join(sorted(PROFILES))}")
    dock: Name | None = Field(default=None, description="a location of the scene; default: where the robot starts")
    missions: dict[Name, SiteMission] = Field(min_length=1)
    triggers: list[SiteTrigger] = Field(min_length=1)
    battery: SiteBattery = Field(default_factory=SiteBattery)

    @field_validator("robot")
    @classmethod
    def _known_robot(cls, robot: str) -> str:
        if robot not in PROFILES:
            raise ValueError(f"unknown robot '{robot}' (known: {', '.join(sorted(PROFILES))})")
        return robot

    @model_validator(mode="after")
    def _consistent(self) -> SiteFile:
        """A trigger names a mission of the site. Several problems are joined by "; " and listed one per line."""
        problems = []
        for i, trigger in enumerate(self.triggers):
            if trigger.mission not in self.missions:
                known = ", ".join(sorted(self.missions))
                problems.append(f"triggers.{i}.mission: no mission '{trigger.mission}' in missions ({known})")
        if problems:
            raise ValueError("; ".join(problems))
        return self


def _same(a: Any, b: Any) -> bool:
    """Equal as YAML reads them: `true` is not 1."""
    return a == b and isinstance(a, bool) == isinstance(b, bool)


def site_errors(raw: Any) -> list[str]:
    """What is wrong with a site given as parsed YAML, one line per problem; empty when it is a site."""
    if not isinstance(raw, dict):
        return ["a site is a mapping with scene, robot, dock, missions and triggers"]
    try:
        SiteFile.model_validate(raw)
    except ValidationError as exc:
        return _lines(exc)
    return []


def parse_site(raw: Any, source: str = "") -> SiteFile:
    """A site from parsed YAML. Raises `SiteError` with every problem, in one line."""
    errors = site_errors(raw)
    if errors:
        where = f" ({source})" if source else ""
        raise SiteError(f"invalid site{where}: {'; '.join(errors)}", errors)
    return SiteFile.model_validate(raw)


def read_site_yaml(text: str, source: str = "") -> Any:
    try:
        return yaml.safe_load(text)
    except yaml.YAMLError as exc:
        where = f" ({source})" if source else ""
        problem = " ".join(str(exc).split())
        raise SiteError(f"invalid site{where}: not valid YAML: {problem}", [f"not valid YAML: {problem}"]) from exc


def load_site(path: Path | str) -> SiteFile:
    return parse_site(read_site_yaml(Path(path).read_text(encoding="utf-8"), str(path)), str(path))


def json_schema() -> dict[str, Any]:
    """The schema of a site file, for editors and for agents that write one."""
    schema = SiteFile.model_json_schema()
    schema["title"] = "Spingi site"
    return schema
