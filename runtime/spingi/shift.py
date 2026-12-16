"""A shift: one robot stays in its scene and serves the missions a schedule puts in its queue (ADR-0032).

The robot is opened once (`session.open_robot`). Every mission is a validated plan run on it (`session.run_plan`)
and leaves its own episode, with times counted from its start, exactly like a run. Between missions the robot goes
back to its dock and waits there, charging, until the next one is due. Phase 1 of the mission layer: missions come
from a schedule only, and a running mission is never interrupted.

Every mission begins where plans are written to begin, at the location the robot starts at: a robot that is
elsewhere is first brought there by a transit, a plan with one `navigate` over straight legs that clear the
obstacles (`spingi.places`), validated and recorded like any other. A mission starts only if the battery, less what
the mission and the walk back to the dock are expected to take, stays above the site's floor; otherwise the robot
charges first. The time is the robot's: simulated time in simulation, so eight hours pass in minutes.

A shift leaves `runs/<shift id>/`: `shift.json` (the report), `shift.jsonl` (its events), a copy of the site, the
plans of its transits, and one episode folder per mission or transit.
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
from typing import Literal

import yaml
from pydantic import BaseModel, Field, computed_field

from spingi import assets
from spingi.core.events import Event, EventLog
from spingi.core.human import ScriptedHuman
from spingi.core.plan import PlanError, Step, TaskPlan, load_plan, validate_plan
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

ENERGY_MARGIN = 1.2  # a walking robot walks more than the straight legs, 5 % more on the yard patrol: room on top
TRANSIT_PREFIX = "transit_to_"
TIME_EPS_S = 1e-6  # simulated time is a sum of steps: a mission due at 1800 s is due at 1799.9999999 s too
EpisodeKind = Literal["mission", "transit"]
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


def check_site(site: Path | str | SiteFile, root: Path | str | None = None) -> SiteCheck:
    """Whether a shift can run on this site: every plan valid for the scene and the robot, the robot starting at a
    location, the dock reachable from there and back, every mission within one charge above the floor."""
    try:
        found = _read_site(site, root)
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


def _read_site(site: Path | str | SiteFile, root: Path | str | None) -> _Site:
    """Every problem at once, as a `SiteError`."""
    path = None
    if not isinstance(site, SiteFile):
        try:
            path = assets.resolve_site(site, root)
        except FileNotFoundError as exc:
            raise SiteError(str(exc)) from exc
        site = load_site(path)
    errors: list[str] = []
    try:
        scene_path = assets.resolve_scene(site.scene, root)
        scene = load_scene(scene_path)
    except (FileNotFoundError, ValueError) as exc:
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
        there = way(scene, scene.locations[start].pose, dock)
        home = way(scene, scene.locations[dock].pose, start)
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
            plan_path = assets.resolve_plan(mission.plan, root)
            plan = load_plan(plan_path)
        except (FileNotFoundError, PlanError) as exc:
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
    status: str = Field(description="as an episode's, or not_started for a mission due when the shift ended")
    reason: str = ""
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


class ShiftReport(BaseModel):
    shift_id: str
    site: str
    scene: str
    robot: str
    mode: str
    status: ShiftStatus
    reason: str = ""
    duration_s: float = Field(description="how long missions could start for")
    ended_s: float = Field(description="shift time when the last episode ended")
    due: int = Field(description="missions the schedule made due during the shift")
    merged: int = Field(description="due again while still waiting: queued once")
    started: int
    succeeded: int
    failed: int
    not_started: int
    transits: int
    late_max_s: float
    late_median_s: float
    battery_min_pct: float
    floor_pct: float
    walked_m: float
    charges: list[Charge]
    episodes: list[EpisodeRun]
    shift_dir: str
    wall_time_s: float

    @computed_field  # in the JSON too, as in a run's report: an invalid site already answers with `ok: false`
    @property
    def ok(self) -> bool:
        return self.status == "completed" and self.failed == 0 and self.not_started == 0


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
) -> ShiftReport:
    """Serves the site's schedule for `duration_s` of robot time and returns the report. A site that cannot run
    raises `SiteError` before a robot is opened. `stop_button`: Ctrl+C e-stops the robot and ends the shift; a
    program without a terminal cancels the task instead, with the same result."""
    if duration_s <= 0:
        raise ValueError("a shift lasts a positive time")
    if mode not in MODES:
        raise ValueError(f"unknown mode {mode!r}; known: {', '.join(MODES)}")
    found = _read_site(site, root)
    shift = _Shift(found, duration_s, mode, seed, on_failure, Path(runs_dir), zip_episodes, on_event)
    task = asyncio.ensure_future(shift.serve())
    if stop_button:
        shift.button = StopButton(shift.robot.adapter, task, shift.log)
        shift.button.install()
    try:
        return await task
    finally:
        if shift.button is not None:
            shift.button.release()


def _cancel_asked() -> bool:
    """Whether the shift's task was asked to stop. A cancellation that lands in a mission is taken by the run, which
    stops the robot and ends as aborted (`session.run_plan`): the shift has to look, or it would serve the next one."""
    task = asyncio.current_task()
    return task is not None and task.cancelling() > 0


@dataclasses.dataclass
class _Due:
    mission: str
    due_s: float
    priority: int
    seq: int

    def order(self) -> tuple[int, float, int]:
        return (-self.priority, self.due_s, self.seq)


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
    ) -> None:
        self.site = site
        self.duration_s = duration_s
        self.mode = mode
        self.on_failure = on_failure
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
            **MODES[mode],
        )
        self.state = load_world(site.scene_path)
        self.robot: OpenRobot = open_robot(self.cfg, self.state, record_dir=None, log=None, simulated_time=True)
        adapter = self.robot.adapter
        self._t0 = adapter.clock.now()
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
        self.episodes: list[EpisodeRun] = []
        self.charges: list[Charge] = []
        self.due = self.merged = 0
        self.battery_min = 100.0
        self.walked_m = 0.0
        self._seq = 0
        self._started_wall = time.perf_counter()

    def now(self) -> float:
        """Shift time: robot seconds since the shift began."""
        return self.robot.adapter.clock.now() - self._t0

    # --- the loop ----------------------------------------------------------------------------------------------
    async def serve(self) -> ShiftReport:
        status: ShiftStatus = "completed"
        reason = ""
        if self.site.path is not None:
            shutil.copyfile(self.site.path, self.dir / "site.yaml")
        self.log.emit(
            "shift.start", site=str(self.site.path or ""), duration_s=self.duration_s, mode=self.mode,
            start=self.site.start, dock=self.site.dock,
        )  # fmt: skip
        try:
            while True:
                self._queue_what_is_due()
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
                    entry = min(self.queue, key=_Due.order)
                    self.queue.remove(entry)
                    await self._serve_one(entry)
                    continue
                await self._go_to(self.site.dock)
                if self._halted():
                    continue
                upcoming = min(self.next_due.values(), default=None)
                if upcoming is None or upcoming >= self.duration_s or self.now() >= self.duration_s:
                    break
                await self._wait(upcoming - self.now())
        except asyncio.CancelledError:
            status, reason = "aborted", "operator stop"
        except Exception as exc:  # noqa: BLE001 - whatever failed, the robot is stopped and the shift recorded
            status, reason = "error", repr(exc)
            with contextlib.suppress(Exception):
                await self.robot.adapter.stop()
        finally:
            with contextlib.suppress(Exception):
                self.robot.adapter.close()
        for entry in sorted(self.queue, key=_Due.order):
            self.episodes.append(
                EpisodeRun(kind="mission", mission=entry.mission, plan_id=self._plan(entry.mission).id,
                           status="not_started", reason="due when the shift ended", due_s=round(entry.due_s, 3))
            )  # fmt: skip
        report = self._report(status, reason)
        self.log.emit("shift.end", status=status, reason=reason, succeeded=report.succeeded, failed=report.failed)
        (self.dir / "shift.json").write_text(report.model_dump_json(indent=2) + "\n", encoding="utf-8")
        return report

    def _queue_what_is_due(self) -> None:
        """Puts in the queue every mission whose time has come; one still waiting is not queued twice."""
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

    async def _serve_one(self, entry: _Due) -> None:
        """Charges if it must, brings the robot to where missions begin, runs the mission. A robot e-stopped on the
        way, or a shift that ended while it charged, leaves the mission in the queue: the report says it did not
        start."""
        await self._charge_for(entry.mission)
        if not self._halted() and self.now() < self.duration_s:
            await self._go_to(self.site.start)
        if self._halted() or self.now() >= self.duration_s:
            self.queue.append(entry)
            return
        path, plan = self.site.plans[entry.mission]
        await self._episode("mission", entry.mission, path, plan, due_s=entry.due_s)

    async def _charge_for(self, name: str) -> None:
        """Charges at the dock first if the mission, the walk back to the dock and, from the dock, the walk to where
        missions begin would take the battery under the floor."""
        floor = self.site.file.battery.floor_pct
        need = self.site.need_pct[name] + self.site.back_pct
        at_start = at_location(self.site.scene, await self.robot.adapter.get_pose()) == self.site.start
        to_start = 0.0 if at_start else self.site.back_pct  # the way from the dock is as long as the way to it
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
            await self._wait((target - battery) / self.charge_rate)

    def _halted(self) -> bool:
        """The robot can serve no more missions: e-stopped, fallen, or stranded away from where it must be."""
        return self.robot.adapter.estopped or self.stranded is not None

    async def _go_to(self, place: str) -> None:
        """A transit to `place`, if the robot is not there: a validated plan with its own episode. A robot that has
        no way there, or does not get there, is stranded: a person must look at it, and the shift ends."""
        pose = await self.robot.adapter.get_pose()
        if at_location(self.site.scene, pose) == place:
            return
        names = way(self.site.scene, pose, place)
        if names is None:
            self.stranded = f"no way to '{place}' from where the robot stands, over straight legs clear of obstacles"
            self.log.emit("transit.refused", to=place, reason=self.stranded)
            return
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

    async def _wait(self, seconds: float) -> None:
        """Waits, charging if on the dock, with a safety monitor watching on the shift's log."""
        if seconds <= TIME_EPS_S:
            return
        adapter = self.robot.adapter
        docked = at_location(self.site.scene, await adapter.get_pose()) == self.site.dock
        start_s, before = self.now(), await adapter.get_battery()
        monitor = SafetyMonitor(adapter, self.log, self.limits, period_s=MONITOR_PERIOD_S)
        await monitor.start()
        try:
            await adapter.wait(seconds, charging=docked)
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
        self, kind: EpisodeKind, name: str, path: Path, plan: TaskPlan, due_s: float | None = None
    ) -> EpisodeRun:
        adapter = self.robot.adapter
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
        cfg = dataclasses.replace(self.cfg, plan=path)
        human = ScriptedHuman(default=self.on_failure)
        status, steps, final = await run_plan(self.robot, cfg, plan, state, human, log, stop_button=False)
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
        self.log.emit("mission.end", episode=kind, mission=name, run=run_id, status=status, reason=reason,
                      battery_pct=run.battery_end_pct)  # fmt: skip
        return run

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
        started = [e for e in missions if e.status != "not_started"]
        late = [e.late_s for e in started if e.late_s is not None]
        return ShiftReport(
            shift_id=self.id,
            site=str(self.site.path or ""),
            scene=str(self.site.scene_path),
            robot=self.robot.profile.name,
            mode=self.mode,
            status=status,
            reason=reason,
            duration_s=self.duration_s,
            ended_s=round(self.now(), 3),
            due=self.due,
            merged=self.merged,
            started=len(started),
            succeeded=sum(1 for e in started if e.status == "success"),
            failed=sum(1 for e in started if e.status != "success"),
            not_started=len(missions) - len(started),
            transits=sum(1 for e in self.episodes if e.kind == "transit"),
            late_max_s=round(max(late, default=0.0), 3),
            late_median_s=round(statistics.median(late), 3) if late else 0.0,
            battery_min_pct=round(self.battery_min, 2),
            floor_pct=self.site.file.battery.floor_pct,
            walked_m=round(self.walked_m, 1),
            charges=self.charges,
            episodes=self.episodes,
            shift_dir=str(self.dir),
            wall_time_s=round(time.perf_counter() - self._started_wall, 2),
        )
