"""One run of a plan in a scene: wires adapter, perceiver, safety monitor, executor and episode writer.

Shared by `spingi run` and `spingi bench` so that a benchmark run is exactly a normal run. A run is three parts:
opening the robot (`open_robot`), running a plan on it (`run_plan`) and writing the episode (`write_run`). A shift
(ADR-0032) opens the robot once and repeats the other two for each plan, so that a mission is exactly a run on a robot
that already stands somewhere.
"""

from __future__ import annotations

import asyncio
import contextlib
import signal
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from spingi.adapters.fake import FakeAdapter
from spingi.core.events import EventLog
from spingi.core.executor import Executor
from spingi.core.plan import TaskPlan, load_plan
from spingi.core.ports import HumanGateway, Perceiver, RobotAdapter
from spingi.core.types import WorldState
from spingi.episode import (
    LocomotionKind,
    OdometryKind,
    PerceptionKind,
    RobotInfo,
    RunConfig,
    RunOutcome,
    write_episode,
    zip_episode,
)
from spingi.perception.fake import FakePerceiver
from spingi.robots import DEFAULT_ROBOT, RobotProfile, get_profile
from spingi.safety import SafetyMonitor
from spingi.scenes import load_safety_limits, load_world
from spingi.skills import default_registry

AdapterKind = Literal["fake", "sim"]
Mode = Literal["fake", "kinematic", "physics", "realistic"]

# How close to the real robot a run is, as settings of a session: the in-memory robot; MuJoCo with the base gliding
# along the path; the robot walking; and walking with drifting odometry, a noisy camera and tags read from frames.
MODES: dict[str, dict] = {
    "fake": {"adapter": "fake"},
    "kinematic": {"adapter": "sim"},
    "physics": {"adapter": "sim", "locomotion": "physics"},
    "realistic": {
        "adapter": "sim",
        "locomotion": "physics",
        "odometry": "drift",
        "camera_noise": True,
        "perception": "markers",
    },
}

MONITOR_PERIOD_S = 0.1  # robot time between safety checks (fast simulation yields every 0.2 s)
ESTOP_TIMEOUT_S = 2.0  # wall-clock limit for a stop or e-stop command to return


@dataclass
class SessionConfig:
    plan: Path
    scene: Path
    adapter: AdapterKind = "fake"
    robot: str = DEFAULT_ROBOT  # a profile alias from spingi.robots: which robot the adapter stands for
    # truth: the perceiver reads the scene's ground truth (with --noise/--sigma); markers: it reads AprilTags from
    # the rendered frames, like it will from a real camera (sim adapter only; noise settings do not apply).
    perception: PerceptionKind = "truth"
    # kinematic: the base glides along the path (fast, exactly repeatable); physics: the robot walks with a learned
    # controller on the scene's ground and can be blocked or fall (sim adapter only, ADR-0015).
    locomotion: LocomotionKind = "kinematic"
    # truth: the robot knows exactly where it is; drift: its pose estimate drifts like a real robot's odometry and
    # only landmarks correct it (physics locomotion only, ADR-0016).
    odometry: OdometryKind = "truth"
    camera_noise: bool = False  # blurred, noisy, JPEG-compressed head-camera frames (sim adapter, ADR-0016)
    runs_dir: Path = Path("runs")
    perception_noise: float = 0.0  # false-negative rate of the perceiver
    position_sigma_m: float = 0.0  # gaussian noise on perceived positions
    seed: int = 0
    realtime: bool = False
    view: bool = False
    record_video: bool = False  # third-person video, runs/<id>/run.mp4 (sim adapter)
    record_camera: bool = False  # the head camera's view at 10 frames per second, runs/<id>/head.mp4 (sim adapter)
    write_episode: bool = True
    zip_episode: bool = False
    # Safety layer S1: the adapter stops the robot if the SafetyMonitor's heartbeat is older than this, in robot time.
    watchdog_ms: int = 500

    def __post_init__(self) -> None:
        """Settings that contradict each other are refused here, before anything is loaded."""
        if self.adapter != "sim":
            if self.perception == "markers":
                raise ValueError("perception 'markers' reads camera images: it needs the sim adapter")
            if self.locomotion == "physics":
                raise ValueError("locomotion 'physics' needs the sim adapter")
            if self.odometry == "drift" or self.camera_noise:
                raise ValueError("odometry drift and camera noise are simulated sensors: they need the sim adapter")
            if self.record_video or self.record_camera:
                raise ValueError("videos are rendered by the simulator: they need the sim adapter")
        if self.odometry == "drift" and self.locomotion != "physics":
            raise ValueError("odometry drift needs physics locomotion: the kinematic base moves exactly")

    def run_config(self) -> RunConfig:
        """The settings an episode keeps, to be run again (spingi replay)."""
        return RunConfig(
            perception_noise=self.perception_noise,
            position_sigma_m=self.position_sigma_m,
            seed=self.seed,
            perception=self.perception,
            locomotion=self.locomotion,
            odometry=self.odometry,
            camera_noise=self.camera_noise,
        )


@dataclass
class SessionResult:
    run_id: str
    run_dir: Path
    status: str
    steps_completed: int
    steps_total: int
    log: EventLog
    video: Path | None = None
    camera_video: Path | None = None
    archive: Path | None = None
    sim_time_s: float | None = None

    @property
    def ok(self) -> bool:
        return self.status == "success"


def new_run_id() -> str:
    return f"r-{time.strftime('%Y%m%d-%H%M%S')}-{uuid.uuid4().hex[:6]}"


@dataclass
class OpenRobot:
    """A robot ready to run plans: the adapter, what reads its camera, its profile. Closed by whoever opened it."""

    adapter: RobotAdapter
    perceiver: Perceiver
    profile: RobotProfile


async def run_session(
    cfg: SessionConfig, human: HumanGateway, log: EventLog | None = None, stop_button: bool = True
) -> SessionResult:
    """`stop_button`: Ctrl+C e-stops the robot and ends the run. A program that runs sessions without a terminal
    (a library call, a server) turns it off and cancels the task instead, with the same result."""
    run_id = log.run_id if log is not None else new_run_id()
    run_dir = cfg.runs_dir / run_id
    log = log or EventLog(run_id=run_id, path=run_dir / "events.jsonl" if cfg.write_episode else None)
    plan: TaskPlan = load_plan(cfg.plan)
    state = load_world(cfg.scene)
    robot = open_robot(cfg, state, record_dir=run_dir if cfg.write_episode else None, log=log)
    try:
        status, steps_completed, _ = await run_plan(robot, cfg, plan, state, human, log, stop_button=stop_button)
    finally:
        with contextlib.suppress(Exception):
            robot.adapter.close()
    return write_run(robot, cfg, plan, run_dir, log, status, steps_completed)


def open_robot(
    cfg: SessionConfig,
    state: WorldState,
    record_dir: Path | None,
    log: EventLog | None,
    simulated_time: bool = False,
) -> OpenRobot:
    """The robot the session stands for, at the scene's start, and what reads its camera. Its first recording writes
    frames under `record_dir` and its own events to `log`. `simulated_time` gives the fake adapter a clock that
    walking and waiting move, as the simulator's is (a shift needs hours to pass at once)."""
    profile = get_profile(cfg.robot)
    adapter, perceiver = _robot_and_perceiver(cfg, profile, state, record_dir, log, simulated_time)
    return OpenRobot(adapter=adapter, perceiver=perceiver, profile=profile)


async def run_plan(
    robot: OpenRobot,
    cfg: SessionConfig,
    plan: TaskPlan,
    state: WorldState,
    human: HumanGateway,
    log: EventLog,
    stop_button: bool = True,
    stop_between_steps: Callable[[], str | None] | None = None,
) -> tuple[str, int, WorldState]:
    """Runs one plan on an open robot and leaves it open: the safety monitor is armed before the first motion
    command, and the robot is stopped if the run did not succeed. Returns the status, the steps completed and the
    world as the run left it (as it began, if the run did not end by itself). `stop_between_steps` is asked before
    every step: a reason ends the run there as aborted, with the world as the steps done left it."""
    adapter = robot.adapter
    executor = Executor(
        registry=default_registry(),
        robot=adapter,
        perceiver=robot.perceiver,
        human=human,
        log=log,
        clock=adapter.clock.now,
        deadline_clock=adapter.clock,
        stop_between_steps=stop_between_steps,
    )
    monitor = SafetyMonitor(adapter, log, load_safety_limits(cfg.scene), period_s=MONITOR_PERIOD_S)
    await monitor.start()  # armed (speed cap, heartbeat) before the first motion command can be issued
    run_task = asyncio.create_task(executor.run(plan, state))
    button = StopButton(adapter, run_task, log)
    if stop_button:
        button.install()

    status, steps_completed, final = "aborted", 0, state
    try:
        status, steps_completed, final = await _outcome(run_task, log, state)
    finally:
        await _stand_down(adapter, monitor, button, success=status == "success")
    return status, steps_completed, final


def write_run(
    robot: OpenRobot, cfg: SessionConfig, plan: TaskPlan, run_dir: Path, log: EventLog, status: str, steps: int
) -> SessionResult:
    """The episode of the run just ended, from the robot's current recording (closed first, if it records videos)."""
    recording = robot.adapter.recording()
    outcome = RunOutcome(plan_id=plan.id, status=status, steps_completed=steps, steps_total=len(plan.steps))
    archive = None
    if cfg.write_episode:
        write_episode(
            run_dir,
            log=log,
            plan_path=cfg.plan,
            scene_path=cfg.scene,
            outcome=outcome,
            robot=RobotInfo(model=robot.profile.name, adapter="sim_mujoco" if cfg.adapter == "sim" else "fake"),
            recording=recording,
            config=cfg.run_config(),
        )
        archive = zip_episode(run_dir) if cfg.zip_episode else None

    camera = recording.camera_video
    return SessionResult(
        run_id=log.run_id,
        run_dir=run_dir,
        status=status,
        steps_completed=steps,
        steps_total=len(plan.steps),
        log=log,
        video=recording.video,
        camera_video=run_dir / camera["file"] if camera else None,
        archive=archive,
        sim_time_s=recording.sim_time_s,
    )


def _robot_and_perceiver(
    cfg: SessionConfig,
    profile: RobotProfile,
    state: WorldState,
    record_dir: Path | None,
    log: EventLog | None,
    simulated_time: bool,
) -> tuple[RobotAdapter, Perceiver]:
    """The robot the session stands for and what reads its camera."""
    if cfg.adapter == "fake":
        robot = FakeAdapter(
            start=state.robot.pose,
            watchdog_ms=cfg.watchdog_ms,
            capabilities=profile.capabilities,
            battery_drain_per_m=profile.battery.drain_pct_per_m,
            charge_pct_per_s=profile.battery.charge_pct_per_s,
            simulated_time=simulated_time,
        )
        objects = list(state.objects.values())
        # sees what the head camera would see from where the fake robot stands, as on the simulator (ADR-0024)
        noise = cfg.perception_noise
        return robot, FakePerceiver(objects=objects, robot=robot, false_negative_rate=noise, seed=cfg.seed)

    from spingi.adapters.sim_mujoco import SimAdapter

    sim = SimAdapter(
        cfg.scene,
        robot=profile,
        realtime=cfg.realtime or cfg.view,
        viewer=cfg.view,
        record_dir=record_dir,
        record_video=cfg.record_video,
        record_camera=cfg.record_camera,
        watchdog_ms=cfg.watchdog_ms,
        locomotion=cfg.locomotion,
        start=state.robot.pose,
        seed=cfg.seed,
        odometry=cfg.odometry,
        camera_noise=cfg.camera_noise,
        log=log,
    )
    if cfg.perception == "markers":
        from spingi.perception.markers import MarkerPerceiver

        return sim, MarkerPerceiver.for_adapter(sim, cfg.scene)
    from spingi.perception.sim import SimPerceiver

    noise = {"false_negative_rate": cfg.perception_noise, "position_sigma_m": cfg.position_sigma_m}
    return sim, SimPerceiver(sim, seed=cfg.seed, **noise)


class StopButton:
    """Ctrl+C is the operator's stop button: it e-stops the robot and ends the run. A second Ctrl+C kills the
    process (the default handler is restored), so a hung e-stop can never trap the operator."""

    def __init__(self, robot: RobotAdapter, run_task: asyncio.Task, log: EventLog) -> None:
        self._robot = robot
        self._run_task = run_task
        self._log = log
        self._loop = asyncio.get_running_loop()
        self._estop: asyncio.Task | None = None
        self._installed = False

    def install(self) -> None:
        try:
            self._loop.add_signal_handler(signal.SIGINT, self._pressed)
            self._installed = True
        except (NotImplementedError, RuntimeError):  # Windows, or not in the main thread
            pass

    def release(self) -> None:
        if self._installed:
            self._loop.remove_signal_handler(signal.SIGINT)
            self._installed = False

    async def wait(self) -> None:
        """Until the e-stop it sent, if any, has returned or failed."""
        if self._estop is not None:
            with contextlib.suppress(Exception):
                await self._estop

    def _pressed(self) -> None:
        if self._estop is None:
            self._estop = self._loop.create_task(asyncio.wait_for(self._robot.estop(), ESTOP_TIMEOUT_S))
            self._run_task.cancel()
            with contextlib.suppress(Exception):
                self._log.emit("operator.stop", reason="interrupt from the console")
        self.release()
        signal.signal(signal.SIGINT, signal.default_int_handler)


async def _outcome(run_task: asyncio.Task, log: EventLog, state: WorldState) -> tuple[str, int, WorldState]:
    """The run's status, completed steps and final world. A run stopped by the operator or ended by an unexpected
    error is recorded as such: whatever happened, the run ends in the log."""
    try:
        result = await run_task
        return result.status, result.steps_completed, result.final_state
    except asyncio.CancelledError:
        steps_completed = log.count("step.end")
        log.emit("run.end", status="aborted", steps_completed=steps_completed, reason="operator stop")
        return "aborted", steps_completed, state
    except Exception as exc:  # noqa: BLE001 - whatever failed, the robot must be stopped and the run recorded
        steps_completed = log.count("step.end")
        with contextlib.suppress(Exception):
            log.emit("run.end", status="error", steps_completed=steps_completed, reason=repr(exc))
        return "error", steps_completed, state


async def _stand_down(robot: RobotAdapter, monitor: SafetyMonitor, stop_button: StopButton, success: bool) -> None:
    """Each step is independent: one failing must not skip the others, and stopping the robot comes first."""
    await stop_button.wait()
    if not success and not robot.estopped:
        with contextlib.suppress(Exception):
            await asyncio.wait_for(robot.stop(), ESTOP_TIMEOUT_S)
    stop_button.release()
    with contextlib.suppress(Exception):
        await monitor.stop()
