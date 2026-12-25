"""A shift: one robot stays in its scene and serves the missions its triggers put in a queue (ADR-0032, ADR-0035).

The robot is opened once (`session.open_robot`). Every mission is a validated plan run on it (`session.run_plan`)
and leaves its own episode, with times counted from its start, exactly like a run. Between missions the robot goes
back to its dock and waits there, charging, until the next one is due.

A mission is due by a schedule or by an event from outside the robot, an alarm. Events come from a timeline
(`spingi.timeline`), written in advance so that the shift can be run again, or from a feed a program posts to while
the shift runs (`spingi.feed`, ADR-0040). The queue goes by priority, then by arrival. A waiting mission of higher
priority interrupts the running one between two steps, never inside one: the run ends as aborted with the reason
`preempted`. An interrupted mission of the schedule is not resumed, the next one on the schedule replaces it; any
other goes back in the queue, from its start.

Every mission begins where plans are written to begin, at the location the robot starts at: a robot that is
elsewhere is first brought there by a transit, a plan with one `navigate` over straight legs that clear the
obstacles and go over no edge of the ground higher than the robot's walking takes (`spingi.places`, ADR-0036),
validated and recorded like any other. A mission starts only if the battery, less what
the mission and the walk back to the dock are expected to take, stays above the site's floor; otherwise the robot
charges first. The time is the robot's: simulated time in simulation, so eight hours pass in minutes. A shift that
listens to a feed runs at the pace of the wall clock instead, as a robot does: an event has no place in a wait that
passes at once.

A shift leaves `runs/<shift id>/`: `shift.json` (the report: every mission, transit and event, and how long the
robot took from an event to its first look), `shift.jsonl` (the shift's own log, with the queue at every change), a
copy of the site and of the timeline, the plans of its transits, and one episode folder per mission or transit.
"""

from __future__ import annotations

import asyncio
import contextlib
import dataclasses
import itertools
import math
import shutil
import statistics
import time
import uuid
from collections.abc import Callable
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, Field, computed_field

from spingi import assets
from spingi.core.events import Event, EventLog
from spingi.core.human import ScriptedHuman
from spingi.core.plan import PlanError, Step, TaskPlan, load_plan, validate_plan
from spingi.core.types import Pose2D
from spingi.feed import EventFeed
from spingi.metrics import percentile
from spingi.places import at_location, length, start_location, way
from spingi.robots import get_profile
from spingi.safety import SafetyMonitor
from spingi.scene_check import WALK_TIME_FACTOR, walking_length
from spingi.scenes import SceneFile, load_safety_limits, load_scene, load_world
from spingi.session import (
    MODES,
    MONITOR_PERIOD_S,
    Mode,
    OpenRobot,
    SessionConfig,
    StopButton,
    new_run_id,
    open_robot,
    run_plan,
    write_run,
)
from spingi.sites import SiteError, SiteFile, load_site
from spingi.skills import default_registry
from spingi.skills.navigate import NavigateParams
from spingi.timeline import ExternalEvent, TimelineError, TimelineFile, load_timeline, timeline_events

ENERGY_MARGIN = 1.2  # a walking robot walks more than the straight legs, 5 % more on the yard patrol: room on top
TRANSIT_PREFIX = "transit_to_"
TIME_EPS_S = 1e-6  # simulated time is a sum of steps: a mission due at 1800 s is due at 1799.9999999 s too
PREEMPTED = "preempted"  # the reason of a run that gave way to a mission of higher priority (ADR-0035)
LOOK_SKILL = "inspect"  # the step that looks at a place: its first success is the answer to an event
LIVE_SLICE_S = 0.5  # a shift that listens waits in slices of this: how long an event can wait for a standing robot
EpisodeKind = Literal["mission", "transit"]
Cause = Literal["schedule", "event"]
EventOutcome = Literal["answered", "no_look", "waiting", "refused", "unmatched"]
ShiftStatus = Literal["completed", "estop", "stranded", "aborted", "error"]


# --- checking a site ---------------------------------------------------------------------------------------------
class MissionCheck(BaseModel):
    plan: str = Field(description="the plan's file")
    plan_id: str
    steps: int
    walking_m: float = Field(description="metres of the plan's legs, from the robot's start")
    need_pct: float = Field(description="percent of a charge the mission is expected to take, with the margin")


class SiteCheck(BaseModel):
    valid: bool
    errors: list[str] = Field(default_factory=list, description="why the shift cannot run, one line each")
    scene: str | None = None
    robot: str | None = None
    start: str | None = Field(default=None, description="the location missions begin at: where the robot starts")
    dock: str | None = None
    missions: dict[str, MissionCheck] = Field(default_factory=dict)


@dataclasses.dataclass
class _Site:
    """A site with its files found and read: what a shift needs to run."""

    file: SiteFile
    path: Path | None
    scene_path: Path
    scene: SceneFile
    plans: dict[str, tuple[Path, TaskPlan]]
    start: str
    dock: str
    need_pct: dict[str, float]
    back_pct: float  # the walk from where missions begin to the dock, with the margin


def check_site(site: Path | str | SiteFile, root: Path | str | None = None, confined: bool = False) -> SiteCheck:
    """Whether a shift can run on this site: every plan valid for the scene and the robot, the robot starting at a
    location, the dock reachable from there and back, every mission within one charge above the floor. `confined`:
    the site, its scene and its plans must be files of the working folder or samples (ADR-0038)."""
    try:
        found = _read_site(site, root, confined)
    except SiteError as exc:
        return SiteCheck(valid=False, errors=exc.errors)
    return SiteCheck(
        valid=True,
        scene=str(found.scene_path),
        robot=found.file.robot,
        start=found.start,
        dock=found.dock,
        missions={
            name: MissionCheck(
                plan=str(path),
                plan_id=plan.id,
                steps=len(plan.steps),
                walking_m=round(walking_length(plan, found.scene), 2),
                need_pct=round(found.need_pct[name], 1),
            )
            for name, (path, plan) in found.plans.items()
        },
    )


def _read_site(site: Path | str | SiteFile, root: Path | str | None, confined: bool = False) -> _Site:
    """Every problem at once, as a `SiteError`. A file outside the working folder is one of them when `confined`."""
    path = None
    if not isinstance(site, SiteFile):
        try:
            path = assets.resolve_site(site, root, confined)
        except (FileNotFoundError, assets.OutsideWorkspace) as exc:
            raise SiteError(str(exc)) from exc
        site = load_site(path)
    errors: list[str] = []
    try:
        scene_path = assets.resolve_scene(site.scene, root, confined)
        scene = load_scene(scene_path)
    except (FileNotFoundError, assets.OutsideWorkspace, ValueError) as exc:
        raise SiteError(f"scene: {exc}") from exc
    profile = get_profile(site.robot)
    start = start_location(scene)
    if start is None:
        errors.append("scene: no location at the robot's start: missions begin there, add one")
    dock = site.dock or start
    if site.dock is not None and site.dock not in scene.locations:
        errors.append(f"dock: no location '{site.dock}' in the scene")
    back_m = 0.0
    if start is not None and dock in scene.locations and dock != start:
        there = way(scene, scene.locations[start].pose, dock, profile.max_step_m)
        home = way(scene, scene.locations[dock].pose, start, profile.max_step_m)
        if there is None or home is None:
            errors.append(f"dock: no way between '{start}', where missions begin, and the dock '{dock}'")
        else:
            back_m = length(scene, scene.locations[start].pose, there)
    drain = profile.battery.drain_pct_per_m * ENERGY_MARGIN
    room = 100.0 - site.battery.floor_pct
    plans: dict[str, tuple[Path, TaskPlan]] = {}
    need: dict[str, float] = {}
    for name, mission in site.missions.items():
        try:
            plan_path = assets.resolve_plan(mission.plan, root, confined)
            plan = load_plan(plan_path)
        except (FileNotFoundError, assets.OutsideWorkspace, PlanError) as exc:
            errors.append(f"missions.{name}: {exc}")
            continue
        problems = validate_plan(plan, default_registry(), profile.capabilities, scene.world().locations)
        errors += [f"missions.{name}: {p}" for p in problems]
        plans[name], need[name] = (plan_path, plan), walking_length(plan, scene) * drain
        total = need[name] + 2 * back_m * drain  # from the dock: the walk to where missions begin, and back
        if total > room:
            errors.append(
                f"missions.{name}: needs about {total:.0f} % of a charge with the walk from the dock and back, more "
                f"than the {room:g} % above the floor: split it, or lower battery.floor_pct"
            )
    if errors:
        raise SiteError("invalid site: " + "; ".join(errors), errors)
    return _Site(site, path, scene_path, scene, plans, start, dock, need, back_m * drain)  # type: ignore[arg-type]


# --- what a shift leaves -----------------------------------------------------------------------------------------
class EpisodeRun(BaseModel):
    """One episode of the shift: a mission, or a transit between places."""

    kind: EpisodeKind
    mission: str = Field(description="the site's name of the mission, or the place a transit went to")
    plan_id: str
    status: str = Field(
        description="as an episode's; not_started for a mission still waiting when the shift ended; refused for one "
        "the robot had no way to begin"
    )
    reason: str = Field(default="", description="preempted for a mission that gave way to a more urgent one")
    cause: Cause | None = Field(default=None, description="what made the mission due; none for a transit")
    events: list[str] = Field(default_factory=list, description="the ids of the events the mission answers")
    interrupted_by: str | None = Field(default=None, description="the mission it gave way to, between two steps")
    due_s: float | None = Field(default=None, description="shift time at which the mission was due")
    start_s: float | None = None
    end_s: float | None = None
    late_s: float | None = Field(default=None, description="how long after it was due the mission started")
    battery_start_pct: float | None = None
    battery_end_pct: float | None = None
    run_id: str | None = None
    episode_dir: str | None = None
    archive: str | None = None


class Charge(BaseModel):
    start_s: float
    end_s: float
    from_pct: float
    to_pct: float


class EventRecord(BaseModel):
    """What happened to one event of the shift."""

    id: str
    name: str
    at_s: float = Field(description="shift time at which it happened")
    data: dict[str, Any] = Field(default_factory=dict)
    received_s: float = Field(description="when the shift took it in: between two steps, or at the end of a wait")
    mission: str | None = Field(default=None, description="the mission of the first trigger that waits for it")
    merged: bool = Field(default=False, description="its mission was already waiting: one run answers both")
    outcome: EventOutcome = Field(
        description="answered: the robot looked; no_look: its mission ended without a look; waiting: its mission "
        "had not run to a look when the shift ended; refused: the robot had no way to begin it; unmatched: no trigger"
    )
    reason: str = ""
    start_s: float | None = Field(default=None, description="when its mission first started")
    look_s: float | None = Field(default=None, description="when the first inspection of its mission succeeded")
    to_look_s: float | None = Field(default=None, description="from the event to that look")
    looked_at: str | None = Field(default=None, description="the place that inspection looked at")
    runs: list[str] = Field(default_factory=list, description="the run ids of its mission, in order")


class ShiftReport(BaseModel):
    shift_id: str
    site: str
    scene: str
    robot: str
    mode: str
    seed: int
    live: bool = Field(
        default=False, description="its events came from a feed, at the pace of the wall clock: it cannot be run again"
    )
    status: ShiftStatus
    reason: str = ""
    duration_s: float = Field(description="how long missions could start for")
    ended_s: float = Field(description="shift time when the last episode ended")
    due: int = Field(description="missions made due during the shift, by the schedule or by an event")
    merged: int = Field(description="due again while still waiting: queued once")
    started: int
    succeeded: int
    failed: int = Field(description="started and ended otherwise than success, not counting the interrupted ones")
    interrupted: int = Field(description="gave way to a mission of higher priority, between two steps")
    refused: int = Field(description="the robot had no way to where missions begin")
    not_started: int
    transits: int
    answered: int = Field(description="events the robot looked at the place of")
    to_look_median_s: float | None = Field(description="from an event to the first look at its place: the median")
    to_look_p95_s: float | None = Field(description="the same, 95th percentile, as bench computes one")
    to_look_max_s: float | None
    late_max_s: float
    late_median_s: float
    battery_min_pct: float
    floor_pct: float
    walked_m: float
    charges: list[Charge]
    episodes: list[EpisodeRun]
    events: list[EventRecord] = Field(description="every event the shift received, in order of time")
    shift_dir: str
    wall_time_s: float

    @computed_field  # in the JSON too, as in a run's report: an invalid site already answers with `ok: false`
    @property
    def ok(self) -> bool:
        return self.status == "completed" and self.failed == 0 and self.not_started == 0 and self.refused == 0


# --- running a shift ---------------------------------------------------------------------------------------------
def new_shift_id() -> str:
    return f"s-{time.strftime('%Y%m%d-%H%M%S')}-{uuid.uuid4().hex[:6]}"


async def run_shift(
    site: Path | str | SiteFile,
    duration_s: float,
    *,
    mode: Mode = "kinematic",
    seed: int = 0,
    on_failure: Literal["abort", "skip", "retry"] = "abort",
    runs_dir: Path | str = Path("runs"),
    root: Path | str | None = None,
    zip_episodes: bool = False,
    on_event: Callable[[Event], None] | None = None,
    stop_button: bool = False,
    events: Path | str | TimelineFile | EventFeed | None = None,
    confined: bool = False,
) -> ShiftReport:
    """Serves the site's triggers for `duration_s` of robot time and returns the report. `events` is the timeline of
    what happens outside the robot during the shift, with `seed` for the times it draws, or a feed a program posts
    to while the shift runs: the shift then runs at the pace of the wall clock and ends when its time is over, or
    when the feed is closed and nothing else is to come. A site that cannot run raises `SiteError`, a file that is
    not a timeline `TimelineError`, both before a robot is opened. `stop_button`: Ctrl+C e-stops the robot and ends
    the shift; a program without a terminal cancels the task instead, with the same result. `confined`: the site,
    what it names and the timeline must be files of the working folder or samples."""
    if duration_s <= 0:
        raise ValueError("a shift lasts a positive time")
    if mode not in MODES:
        raise ValueError(f"unknown mode {mode!r}; known: {', '.join(MODES)}")
    found = _read_site(site, root, confined)
    feed = events if isinstance(events, EventFeed) else None
    timeline_path, timeline = (None, None) if feed is not None else _read_timeline(events, root, confined)
    happening = timeline_events(timeline, duration_s, seed) if timeline is not None else []
    shift = _Shift(found, duration_s, mode, seed, on_failure, Path(runs_dir), zip_episodes, on_event, feed)
    shift.take_timeline(happening, timeline_path)
    task = asyncio.ensure_future(shift.serve())
    if stop_button:
        shift.button = StopButton(shift.robot.adapter, task, shift.log)
        shift.button.install()
    try:
        return await task
    finally:
        if shift.button is not None:
            shift.button.release()


def _read_timeline(events: Path | str | TimelineFile | None, root: Path | str | None, confined: bool = False):
    """The timeline and the file it was read from, if any."""
    if events is None or isinstance(events, TimelineFile):
        return None, events
    try:
        path = assets.resolve_timeline(events, root, confined)
    except (FileNotFoundError, assets.OutsideWorkspace) as exc:
        raise TimelineError(str(exc)) from exc
    return path, load_timeline(path)


def _cancel_asked() -> bool:
    """Whether the shift's task was asked to stop. A cancellation that lands in a mission is taken by the run, which
    stops the robot and ends as aborted (`session.run_plan`): the shift has to look, or it would serve the next one."""
    task = asyncio.current_task()
    return task is not None and task.cancelling() > 0


@dataclasses.dataclass
class _Due:
    """A mission waiting in the queue. `due_s` is when it arrived: its time on the schedule, or its event's."""

    mission: str
    due_s: float
    priority: int
    seq: int
    cause: Cause = "schedule"
    events: list[str] = dataclasses.field(default_factory=list)

    def order(self) -> tuple[int, float, int]:
        return (-self.priority, self.due_s, self.seq)

    def goes_back_when_interrupted(self) -> bool:
        """A mission of the schedule is replaced by the next one; one that answers an event is still owed."""
        return self.cause != "schedule" or bool(self.events)


def _first_look(events: list[Event]) -> tuple[float, str] | None:
    """When, in the run's own time, and where a run first looked at a place: its first inspection that succeeded."""
    targets = {e.data.get("index"): e.data.get("params", {}).get("target") for e in events if e.kind == "step.start"}
    for e in events:
        if e.kind == "step.end" and e.data.get("skill") == LOOK_SKILL and e.data.get("outcome") == "success":
            return float(e.data.get("sim_t", 0.0)), str(targets.get(e.data.get("index")) or "")
    return None


class _Shift:
    def __init__(
        self,
        site: _Site,
        duration_s: float,
        mode: Mode,
        seed: int,
        on_failure: str,
        runs_dir: Path,
        zip_episodes: bool,
        on_event: Callable[[Event], None] | None,
        feed: EventFeed | None = None,
    ) -> None:
        self.site = site
        self.duration_s = duration_s
        self.mode = mode
        self.seed = seed
        self.on_failure = on_failure
        self.feed = feed
        self.id = new_shift_id()
        self.dir = runs_dir / self.id
        self.dir.mkdir(parents=True, exist_ok=False)
        first_plan = next(iter(site.plans.values()))[0]
        self.cfg = SessionConfig(
            plan=first_plan,
            scene=site.scene_path,
            robot=site.file.robot,
            runs_dir=self.dir,
            seed=seed,
            zip_episode=zip_episodes,
            realtime=feed is not None,
            **MODES[mode],
        )
        self.state = load_world(site.scene_path)
        self.robot: OpenRobot = open_robot(self.cfg, self.state, record_dir=None, log=None, simulated_time=feed is None)
        adapter = self.robot.adapter
        self._t0 = adapter.clock.now()
        if feed is not None:
            feed.clock = self.now  # an event's time is the robot's when it is posted, not when it is taken in
        self.log = EventLog(run_id=self.id, path=self.dir / "shift.jsonl", sim_clock=self.now)
        if on_event is not None:
            self.log.subscribe(on_event)
        self.button: StopButton | None = None
        self.stranded: str | None = None  # why the robot cannot reach where it must be: the shift ends
        self.limits = load_safety_limits(site.scene_path)
        self.drain = self.robot.profile.battery.drain_pct_per_m * ENERGY_MARGIN
        self.charge_rate = self.robot.profile.battery.charge_pct_per_s
        self.queue: list[_Due] = []
        self.next_due = {i: t.first for i, t in enumerate(site.file.triggers) if t.every is not None}
        self.timeline: list[ExternalEvent] = []  # what is still to happen outside the robot, in order of time
        self.timeline_path: Path | None = None
        self.records: dict[str, EventRecord] = {}
        self.running: dict[str, str] | None = None  # the episode in progress, for the queue the log tells
        self._told: dict[str, Any] | None = None
        self.episodes: list[EpisodeRun] = []
        self.charges: list[Charge] = []
        self.due = self.merged = 0
        self.battery_min = 100.0
        self.walked_m = 0.0
        self._seq = 0
        self._posted = 0  # events taken from the feed: their ids go e1, e2, ... in order of arrival
        self._started_wall = time.perf_counter()

    def now(self) -> float:
        """Shift time: robot seconds since the shift began."""
        return self.robot.adapter.clock.now() - self._t0

    def take_timeline(self, events: list[ExternalEvent], path: Path | None) -> None:
        self.timeline, self.timeline_path = list(events), path

    # --- the loop ----------------------------------------------------------------------------------------------
    async def serve(self) -> ShiftReport:
        status: ShiftStatus = "completed"
        reason = ""
        if self.site.path is not None:
            shutil.copyfile(self.site.path, self.dir / "site.yaml")
        if self.timeline_path is not None:
            shutil.copyfile(self.timeline_path, self.dir / "events.yaml")
        self.log.emit(
            "shift.start", site=str(self.site.path or ""), duration_s=self.duration_s, mode=self.mode,
            start=self.site.start, dock=self.site.dock, seed=self.seed, events=len(self.timeline),
            live=self.feed is not None,
        )  # fmt: skip
        end = self.duration_s
        try:
            while True:
                self._take_in()
                if _cancel_asked():
                    status, reason = "aborted", "operator stop"
                    break
                if self.robot.adapter.estopped:
                    status, reason = "estop", "the robot is e-stopped or fell: a person must reset it"
                    break
                if self.stranded is not None:
                    status, reason = "stranded", self.stranded
                    break
                if self.queue and self.now() < self.duration_s:
                    await self._serve_one(min(self.queue, key=_Due.order))
                    continue
                await self._go_to(self.site.dock)
                if self._halted():
                    continue
                upcoming = self._next_arrival()
                if self._listening():  # an event can arrive at any time: the wait goes to the end of the shift
                    if self.now() >= end - TIME_EPS_S:
                        break
                    await self._wait(min(end, upcoming if upcoming is not None else end) - self.now())
                    continue
                if upcoming is None or upcoming >= end or self.now() >= end:
                    break
                await self._wait(upcoming - self.now())
        except asyncio.CancelledError:
            status, reason = "aborted", "operator stop"
        except Exception as exc:  # noqa: BLE001 - whatever failed, the robot is stopped and the shift recorded
            status, reason = "error", repr(exc)
            with contextlib.suppress(Exception):
                await self.robot.adapter.stop()
        finally:
            if self.feed is not None:
                self.feed.clock = None
            with contextlib.suppress(Exception):
                self.robot.adapter.close()
        for entry in sorted(self.queue, key=_Due.order):
            self.episodes.append(self._unserved(entry, "not_started", "due when the shift ended"))
        report = self._report(status, reason)
        self.log.emit("shift.end", status=status, reason=reason, succeeded=report.succeeded, failed=report.failed)
        (self.dir / "shift.json").write_text(report.model_dump_json(indent=2) + "\n", encoding="utf-8")
        return report

    def _take_in(self) -> None:
        """Puts in the queue every mission whose time has come, by the schedule or by an event that happened; one
        still waiting is not queued twice. Called between missions, at the end of a wait and between two steps."""
        now = self.now()
        for i in self.next_due:
            trigger = self.site.file.triggers[i]
            while self.next_due[i] <= now + TIME_EPS_S and self.next_due[i] < self.duration_s:
                due_s = self.next_due[i]
                self.next_due[i] += trigger.every
                self.due += 1
                if any(e.mission == trigger.mission for e in self.queue):
                    self.merged += 1
                    self.log.emit("mission.merged", mission=trigger.mission, due_s=round(due_s, 3))
                    continue
                priority = self.site.file.missions[trigger.mission].priority
                self._seq += 1
                self.queue.append(_Due(trigger.mission, due_s, priority, self._seq))
                self.log.emit("mission.due", mission=trigger.mission, due_s=round(due_s, 3), priority=priority)
        while self.timeline and self.timeline[0].at_s <= now + TIME_EPS_S:
            self._receive(self.timeline.pop(0), now)
        if self.feed is not None:
            for line, problem in self.feed.take_invalid():
                self.log.emit("event.invalid", line=line, reason=problem)
            for arrival in self.feed.take():
                self._posted += 1
                at_s = now if arrival.at_s is None else min(arrival.at_s, now)  # one posted before the shift: now
                self._receive(
                    ExternalEvent(id=f"e{self._posted}", name=arrival.name, at_s=round(at_s, 3), data=arrival.data), now
                )
        self._tell()

    def _listening(self) -> bool:
        """A feed that can still bring an event, or holds one not taken in yet."""
        return self.feed is not None and (not self.feed.closed or self.feed.pending())

    def _tell(self) -> None:
        """The queue as it stands, in the shift's log, when it changed: what runs and what waits, most urgent first.
        What a console shows and what a program that sends events reads."""
        waiting = [
            {"mission": e.mission, "priority": e.priority, "due_s": round(e.due_s, 3), "cause": e.cause,
             "events": list(e.events)}
            for e in sorted(self.queue, key=_Due.order)
        ]  # fmt: skip
        told = {"running": self.running, "waiting": waiting}
        if told != self._told:
            self._told = told
            self.log.emit("shift.queue", **told)

    def _receive(self, event: ExternalEvent, now: float) -> None:
        """An event becomes the mission of the first trigger that waits for it; with none, it is recorded and left.
        `now` is the time it is taken in at: one reading for the event's time and this one, or a live clock moves
        between the two."""
        record = EventRecord(**event.model_dump(), received_s=round(now, 3), outcome="unmatched")
        self.records[event.id] = record
        self.log.emit("event.received", event=event.id, name=event.name, at_s=event.at_s, data=event.data)
        trigger = next((t for t in self.site.file.triggers if t.matches(event.name, event.data)), None)
        if trigger is None:
            record.reason = "no trigger of the site waits for it"
            self.log.emit("event.unmatched", event=event.id, name=event.name)
            return
        record.mission, record.outcome = trigger.mission, "waiting"
        self.due += 1
        waiting = next((e for e in self.queue if e.mission == trigger.mission), None)
        if waiting is not None:
            waiting.events.append(event.id)
            record.merged = True
            self.merged += 1
            self.log.emit("mission.merged", mission=trigger.mission, due_s=event.at_s, event=event.id)
            return
        priority = self.site.file.missions[trigger.mission].priority
        self._seq += 1
        self.queue.append(_Due(trigger.mission, event.at_s, priority, self._seq, "event", [event.id]))
        self.log.emit("mission.queued", mission=trigger.mission, due_s=event.at_s, priority=priority, event=event.id)

    def _next_arrival(self, above: int | None = None) -> float | None:
        """Shift time of the next thing that can put a mission in the queue: an event, or a time of the schedule;
        with `above`, only of a mission of higher priority than that."""
        missions = self.site.file.missions
        times = [
            due
            for i, due in self.next_due.items()
            if above is None or missions[self.site.file.triggers[i].mission].priority > above
        ]
        if self.timeline:
            times.append(self.timeline[0].at_s)
        return min(times, default=None)

    def _more_urgent(self, priority: int) -> _Due | None:
        """The first mission in the queue, if its priority is higher: what a running mission gives way to."""
        self._take_in()
        best = min(self.queue, key=_Due.order, default=None)
        return best if best is not None and best.priority > priority else None

    async def _serve_one(self, entry: _Due) -> None:
        """Charges if it must, brings the robot to where missions begin, runs the mission. The mission stays in the
        queue until it starts, so that one due again meanwhile is not queued twice: a robot e-stopped on the way, a
        shift that ended while it charged or a more urgent mission that arrived leave it there. One the robot has no
        way to begin is refused."""
        await self._charge_for(entry)
        if self._may_start(entry) and not await self._go_to(self.site.start):
            self._refuse(entry, self.stranded or "")
            return
        if not self._may_start(entry):
            return
        self.queue.remove(entry)
        path, plan = self.site.plans[entry.mission]
        run = await self._episode("mission", entry.mission, path, plan, entry)
        if run.interrupted_by is not None and entry.goes_back_when_interrupted():
            self.queue.append(entry)
            self.log.emit("mission.queued", mission=entry.mission, due_s=round(entry.due_s, 3),
                          priority=entry.priority, events=entry.events, again=True)  # fmt: skip

    def _may_start(self, entry: _Due) -> bool:
        return not self._halted() and self.now() < self.duration_s and self._more_urgent(entry.priority) is None

    def _unserved(self, entry: _Due, status: str, reason: str) -> EpisodeRun:
        return EpisodeRun(
            kind="mission",
            mission=entry.mission,
            plan_id=self._plan(entry.mission).id,
            status=status,
            reason=reason,
            cause=entry.cause,
            events=entry.events,
            due_s=round(entry.due_s, 3),
        )

    def _refuse(self, entry: _Due, reason: str) -> None:
        self.queue.remove(entry)
        self.episodes.append(self._unserved(entry, "refused", reason))
        for event_id in entry.events:
            self.records[event_id].outcome, self.records[event_id].reason = "refused", reason
        self.log.emit("mission.refused", mission=entry.mission, reason=reason, events=entry.events)

    async def _charge_for(self, entry: _Due) -> None:
        """Charges at the dock first if the mission, the walk back to the dock and, from the dock, the walk to where
        missions begin would take the battery under the floor. The wait ends early when a more urgent mission
        arrives."""
        name = entry.mission
        floor = self.site.file.battery.floor_pct
        need = self.site.need_pct[name] + self.site.back_pct
        # after an interruption the robot stands anywhere: the walk to where missions begin is what it is from there
        pose = await self.robot.adapter.get_pose()
        to_start = length(self.site.scene, pose, self._way(pose, self.site.start) or []) * self.drain
        battery = await self.robot.adapter.get_battery()
        if battery - need - to_start >= floor:
            return
        await self._go_to(self.site.dock)
        if self._halted():
            return
        target = min(100.0, floor + need + self.site.back_pct + 2.0)
        battery = await self.robot.adapter.get_battery()
        if target > battery:
            self.log.emit("mission.waits_for_charge", mission=name, battery_pct=round(battery, 1), target_pct=target)
        # past the shift's time nothing starts, and a time of the schedule that will not come would end no wait
        while self._may_start(entry):
            left = (target - await self.robot.adapter.get_battery()) / self.charge_rate
            if left <= TIME_EPS_S:
                return
            upcoming = self._next_arrival(above=entry.priority)
            await self._wait(left if upcoming is None else min(left, upcoming - self.now()))

    def _halted(self) -> bool:
        """The robot can serve no more missions: e-stopped, fallen, or stranded away from where it must be."""
        return self.robot.adapter.estopped or self.stranded is not None

    async def _go_to(self, place: str) -> bool:
        """A transit to `place`, if the robot is not there: a validated plan with its own episode, never interrupted.
        A robot that has no way there, or does not get there, is stranded: a person must look at it, and the shift
        ends. False when there was no way, and the robot did not move."""
        pose = await self.robot.adapter.get_pose()
        if at_location(self.site.scene, pose) == place:
            return True
        names = self._way(pose, place)
        if names is None:
            self.stranded = (
                f"no way to '{place}' from where the robot stands, over straight legs clear of obstacles and of edges "
                "of the ground its walking does not take"
            )
            self.log.emit("transit.refused", to=place, reason=self.stranded)
            return False
        speed = min(NavigateParams.model_fields["max_speed"].default, self.site.scene.safety.max_speed or 99.0)
        seconds = length(self.site.scene, pose, names) / speed
        plan = TaskPlan(
            id=f"{TRANSIT_PREFIX}{place}",
            description=f"Transit to {place}, over the places the shift chose",
            steps=[
                Step(
                    skill="navigate",
                    params={"to": names[-1], "via": names[:-1], "max_speed": speed},
                    deadline_s=max(60.0, seconds * WALK_TIME_FACTOR + 30.0),
                )
            ],
        )
        path = self.dir / "plans" / f"{plan.id}.yaml"
        path.parent.mkdir(parents=True, exist_ok=True)
        text = yaml.safe_dump(plan.model_dump(exclude_defaults=True), sort_keys=False, allow_unicode=True)
        path.write_text(text, encoding="utf-8")
        transit = await self._episode("transit", place, path, plan)
        if at_location(self.site.scene, await self.robot.adapter.get_pose()) != place:
            self.stranded = f"the transit to '{place}' ended {transit.status} away from it: {transit.reason}"
        return True

    def _way(self, pose: Pose2D, place: str) -> list[str] | None:
        """The places to walk through to `place`, over legs this robot can walk (`places.way`)."""
        return way(self.site.scene, pose, place, self.robot.profile.max_step_m)

    async def _wait(self, seconds: float) -> None:
        """Waits, charging if on the dock, with a safety monitor watching on the shift's log. A shift that listens
        waits in slices and stops at the first one that finds something posted."""
        if seconds <= TIME_EPS_S:
            return
        adapter = self.robot.adapter
        docked = at_location(self.site.scene, await adapter.get_pose()) == self.site.dock
        start_s, before = self.now(), await adapter.get_battery()
        monitor = SafetyMonitor(adapter, self.log, self.limits, period_s=MONITOR_PERIOD_S)
        await monitor.start()
        try:
            if self.feed is None:
                await adapter.wait(seconds, charging=docked)
            else:
                left = seconds
                while left > TIME_EPS_S and not self.feed.pending():
                    step = min(left, LIVE_SLICE_S)
                    await adapter.wait(step, charging=docked)
                    left -= step
        finally:
            await monitor.stop()
        after = await adapter.get_battery()
        self.battery_min = min(self.battery_min, before, after)
        if docked and after > before:
            charge = Charge(start_s=round(start_s, 3), end_s=round(self.now(), 3), from_pct=round(before, 2),
                            to_pct=round(after, 2))  # fmt: skip
            self.charges.append(charge)
            self.log.emit("charge", **charge.model_dump())

    async def _episode(
        self, kind: EpisodeKind, name: str, path: Path, plan: TaskPlan, entry: _Due | None = None
    ) -> EpisodeRun:
        """One plan run on the robot, with its own episode. A mission (`entry`) gives way, between two steps, to a
        waiting mission of higher priority, while missions may still start."""
        adapter = self.robot.adapter
        due_s = entry.due_s if entry is not None else None
        gave_way_to: list[str] = []

        def more_urgent() -> str | None:
            best = self._more_urgent(entry.priority) if entry is not None and self.now() < self.duration_s else None
            if best is None:
                return None
            gave_way_to.append(best.mission)
            self.log.emit("mission.interrupted", mission=name, run=run_id, by=best.mission, priority=best.priority)
            return PREEMPTED

        run_id = new_run_id()
        run_dir = self.dir / run_id
        t0 = adapter.clock.now()
        log = EventLog(run_id=run_id, path=run_dir / "events.jsonl", sim_clock=lambda: adapter.clock.now() - t0)
        adapter.begin_recording(run_dir, log)
        state = self.state.model_copy(deep=True)
        state.robot.pose = await adapter.get_pose()
        state.robot.battery_pct = battery = await adapter.get_battery()
        state.robot.mode = "idle"
        start_s = self.now()
        self.log.emit("mission.start", episode=kind, mission=name, plan_id=plan.id, run=run_id,
                      **({"due_s": round(due_s, 3)} if due_s is not None else {}))  # fmt: skip
        self.running = {"episode": kind, "mission": name, "run": run_id}
        self._tell()
        cfg = dataclasses.replace(self.cfg, plan=path)
        human = ScriptedHuman(default=self.on_failure)
        status, steps, final = await run_plan(
            self.robot, cfg, plan, state, human, log, stop_button=False, stop_between_steps=more_urgent
        )
        self.state = final
        trajectory = adapter.recording().trajectory
        self._account(trajectory)
        result = write_run(self.robot, cfg, plan, run_dir, log, status, steps)
        reason = next((str(e.data.get("reason") or "") for e in reversed(log.events) if e.kind == "run.end"), "")
        run = EpisodeRun(
            kind=kind,
            mission=name,
            plan_id=plan.id,
            status=status,
            reason=reason,
            cause=entry.cause if entry is not None else None,
            events=list(entry.events) if entry is not None else [],
            interrupted_by=gave_way_to[0] if gave_way_to and reason == PREEMPTED else None,
            due_s=None if due_s is None else round(due_s, 3),
            start_s=round(start_s, 3),
            end_s=round(self.now(), 3),
            late_s=None if due_s is None else round(start_s - due_s, 3),
            battery_start_pct=round(battery, 2),
            battery_end_pct=round(await adapter.get_battery(), 2),
            run_id=run_id,
            episode_dir=str(run_dir),
            archive=str(result.archive) if result.archive else None,
        )
        self.episodes.append(run)
        if entry is not None:
            self._answer(entry, run, _first_look(log.events))
        self.log.emit("mission.end", episode=kind, mission=name, run=run_id, status=status, reason=reason,
                      battery_pct=run.battery_end_pct)  # fmt: skip
        self.running = None
        self._tell()
        return run

    def _answer(self, entry: _Due, run: EpisodeRun, look: tuple[float, str] | None) -> None:
        """What a mission's run did for the events it answers: the first look counts, from the event's own time."""
        for event_id in entry.events:
            record = self.records[event_id]
            record.runs.append(run.run_id or "")
            if record.start_s is None:
                record.start_s = run.start_s
            if look is not None and record.look_s is None:
                record.look_s = round((run.start_s or 0.0) + look[0], 3)
                record.to_look_s = round(record.look_s - record.at_s, 3)
                record.looked_at, record.outcome, record.reason = look[1], "answered", ""
                self.log.emit("event.answered", event=event_id, mission=entry.mission, run=run.run_id,
                              to_look_s=record.to_look_s, looked_at=look[1])  # fmt: skip
            elif record.look_s is None and run.interrupted_by is None:
                record.outcome = "no_look"
                record.reason = f"its mission ended {run.status} without an inspection that succeeded"

    def _account(self, trajectory: list[dict]) -> None:
        """The lowest battery and the metres walked, from the episode's trajectory."""
        points = [(row["robot"]["x"], row["robot"]["y"]) for row in trajectory]
        self.walked_m += sum(math.dist(a, b) for a, b in itertools.pairwise(points))
        levels = [row["battery_pct"] for row in trajectory if row.get("battery_pct") is not None]
        if levels:
            self.battery_min = min(self.battery_min, *levels)

    def _plan(self, mission: str) -> TaskPlan:
        return self.site.plans[mission][1]

    def _report(self, status: ShiftStatus, reason: str) -> ShiftReport:
        missions = [e for e in self.episodes if e.kind == "mission"]
        started = [e for e in missions if e.status not in ("not_started", "refused")]
        interrupted = [e for e in started if e.interrupted_by is not None]
        late = [e.late_s for e in started if e.late_s is not None]
        looks = sorted(r.to_look_s for r in self.records.values() if r.to_look_s is not None)
        for record in self.records.values():
            if record.outcome == "waiting":
                record.reason = "its mission had not run to a look when the shift ended"
        return ShiftReport(
            shift_id=self.id,
            site=str(self.site.path or ""),
            scene=str(self.site.scene_path),
            robot=self.robot.profile.name,
            mode=self.mode,
            seed=self.seed,
            live=self.feed is not None,
            status=status,
            reason=reason,
            duration_s=self.duration_s,
            ended_s=round(self.now(), 3),
            due=self.due,
            merged=self.merged,
            started=len(started),
            succeeded=sum(1 for e in started if e.status == "success"),
            failed=sum(1 for e in started if e.status != "success" and e.interrupted_by is None),
            interrupted=len(interrupted),
            refused=sum(1 for e in missions if e.status == "refused"),
            not_started=sum(1 for e in missions if e.status == "not_started"),
            transits=sum(1 for e in self.episodes if e.kind == "transit"),
            answered=len(looks),
            to_look_median_s=round(statistics.median(looks), 3) if looks else None,
            to_look_p95_s=round(percentile(looks, 0.95), 3) if looks else None,
            to_look_max_s=looks[-1] if looks else None,
            late_max_s=round(max(late, default=0.0), 3),
            late_median_s=round(statistics.median(late), 3) if late else 0.0,
            battery_min_pct=round(self.battery_min, 2),
            floor_pct=self.site.file.battery.floor_pct,
            walked_m=round(self.walked_m, 1),
            charges=self.charges,
            episodes=self.episodes,
            events=list(self.records.values()),
            shift_dir=str(self.dir),
            wall_time_s=round(time.perf_counter() - self._started_wall, 2),
        )
