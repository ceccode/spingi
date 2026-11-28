"""FakeAdapter: in-memory, instantaneous robot for unit tests and development without hardware.

Simulates the few things that matter to the runtime: pose, battery, e-stop, speed clamp,
optional latency, optional watchdog. Records every call in `calls`.

Its robot time is the wall clock, while the time "as if" it walked (`sim_time_s`) goes into the episode. A robot
that serves a shift needs hours to pass at once: with `simulated_time` its clock is that "as if" time, which walking
and waiting move (ADR-0032).
"""

from __future__ import annotations

import asyncio
import time
from pathlib import Path
from typing import Literal

from spingi.core.clock import SteppedClock, WallClock
from spingi.core.ports import (
    ALL_CAPABILITIES,
    Arm,
    Capability,
    CapabilityMissing,
    EventSink,
    Frame,
    GripResult,
    JointState,
    Recording,
    RobotEstopped,
)
from spingi.core.types import Pose2D, Pose3D
from spingi.robots import Battery

WAIT_STEP_S = 0.25  # with a simulated clock, a wait passes in steps the safety monitor beats between

EstopEngaged = RobotEstopped  # kept as an alias for existing imports


class WatchdogExpired(RuntimeError):
    """The safety monitor's heartbeat is older than the watchdog allows."""


class FakeAdapter:
    def __init__(
        self,
        start: Pose2D | None = None,
        battery_pct: float = 100.0,
        speed_cap: float = 1.0,
        walk_delay_s: float = 0.0,
        battery_drain_per_m: float = Battery().drain_pct_per_m,
        charge_pct_per_s: float = Battery().charge_pct_per_s,
        watchdog_ms: int | None = None,
        clock=time.monotonic,
        capabilities: frozenset[Capability] = ALL_CAPABILITIES,
        simulated_time: bool = False,
    ) -> None:
        self.capabilities = capabilities
        self.pose = start or Pose2D(x=0.0, y=0.0, yaw=0.0)
        self.battery_pct = battery_pct
        self.speed_cap = speed_cap
        self.walk_delay_s = walk_delay_s
        self.battery_drain_per_m = battery_drain_per_m
        self.charge_pct_per_s = charge_pct_per_s
        self.watchdog_ms = watchdog_ms
        self.simulated_time = simulated_time
        self._stepped = SteppedClock(lambda: self.sim_time_s) if simulated_time else None
        self._clock = (lambda: self.sim_time_s) if simulated_time else clock  # the watchdog counts robot time
        self.sim_time_s = 0.0  # advances by distance/speed on each walk_to: time "as if" it were walking
        self._t0 = 0.0  # when the current recording began
        self._last_heartbeat = self._clock()
        self.estopped = False
        self.blocked_by: str | None = None  # 'watchdog' when the watchdog stopped the last move
        self.stop_called = 0
        self.last_applied_speed: float | None = None
        self.calls: list[tuple[str, dict]] = []
        self.mode: Literal["idle", "walking", "manipulating", "estop"] = "idle"
        self._frame_counter = 0
        self.gripper_closed = False
        self.grasp_fails = False
        self.trajectory: list[dict] = []
        self._sample()

    # --- locomotion --------------------------------------------------------
    async def walk_to(self, pose: Pose2D, max_speed: float) -> None:
        self._record("walk_to", pose=pose.model_dump(), max_speed=max_speed)
        self._guard()
        self.last_applied_speed = min(max_speed, self.speed_cap)
        self.blocked_by = None
        self.mode = "walking"
        if self.walk_delay_s:
            await asyncio.sleep(self.walk_delay_s)
        if self._watchdog_expired():
            self.blocked_by = "watchdog"
            await self.stop()
            return
        distance = self.pose.distance_to(pose)
        self._sample()
        self.battery_pct = max(0.0, self.battery_pct - distance * self.battery_drain_per_m)
        self.sim_time_s += distance / self.last_applied_speed
        self.pose = pose
        self.mode = "idle"
        self._sample()
        if self._stepped is not None:  # the time jumped: the safety monitor looks again before the next command
            self._stepped.advance()
            await asyncio.sleep(0)

    async def stop(self) -> None:
        self._record("stop")
        self.stop_called += 1
        if self.mode != "estop":
            self.mode = "idle"

    async def get_pose(self) -> Pose2D:
        return self.pose

    async def relocalize(self, pose: Pose2D) -> None:
        """The fake's odometry never drifts: a correction simply becomes its pose."""
        self._record("relocalize", pose=pose.model_dump())
        self.pose = pose

    # --- manipulation ------------------------------------------------------
    async def move_arm(self, arm: Arm, target: Pose3D, duration_s: float) -> None:
        self._record("move_arm", arm=arm, target=target.model_dump(), duration_s=duration_s)
        self._need("arm")
        self._guard()
        self.mode = "manipulating"
        self.mode = "idle"

    async def gripper(self, arm: Arm, action: Literal["open", "close"]) -> GripResult:
        """Closing always grasps something (the fake cannot tell what); `grasp_fails` simulates an empty grasp."""
        self._record("gripper", arm=arm, action=action)
        self._need("arm")
        self._guard()
        self.gripper_closed = action == "close" and not self.grasp_fails
        return GripResult(holding=self.gripper_closed)

    # --- sensors -----------------------------------------------------------
    async def get_camera(self, name: str = "head") -> Frame:
        self._frame_counter += 1
        return Frame(id=f"fake-{self._frame_counter}", ts=self._clock(), camera=name)

    async def get_joint_state(self) -> JointState:
        return JointState(names=[], positions=[])

    async def get_battery(self) -> float:
        return self.battery_pct

    # --- safety ------------------------------------------------------------
    async def estop(self) -> None:
        self._record("estop")
        self.estopped = True
        self.mode = "estop"

    async def heartbeat(self) -> None:
        self._last_heartbeat = self._clock()

    @property
    def clock(self):
        """The fake moves instantly, so its robot time is wall-clock time; with `simulated_time`, the time "as if"."""
        return self._stepped if self._stepped is not None else WallClock()

    def set_speed_limit(self, max_speed: float) -> float:
        self.speed_cap = min(self.speed_cap, max_speed)
        return self.speed_cap

    # --- standing between plans (a shift, ADR-0032) ----------------------------
    async def wait(self, seconds: float, charging: bool = False) -> None:
        """Stands still for `seconds`; on the dock the battery fills. With a simulated clock the time passes at once,
        in steps the safety monitor beats between; otherwise it is waited."""
        self._record("wait", seconds=seconds, charging=charging)
        end = self.sim_time_s + seconds
        while self.sim_time_s < end - 1e-9:
            step = min(WAIT_STEP_S, end - self.sim_time_s) if self._stepped is not None else end - self.sim_time_s
            if self._stepped is None:
                await asyncio.sleep(step)
            self.sim_time_s += step
            if charging:
                self.battery_pct = min(100.0, self.battery_pct + step * self.charge_pct_per_s)
            if self._stepped is not None:
                self._stepped.advance()
                await asyncio.sleep(0)
        self.sim_time_s = max(self.sim_time_s, end)  # the sum of the steps can fall a hair short of the end
        self._sample()

    def begin_recording(self, record_dir: Path | None, log: EventSink | None) -> None:
        """The next episode's trajectory, with times from now. The fake writes no frames and no events of its own."""
        self._t0 = self.sim_time_s
        self.trajectory = []
        self._sample()

    # --- lifecycle ---------------------------------------------------------
    def close(self) -> None:
        """Nothing to release: the fake has no viewer, renderer or file."""

    def recording(self) -> Recording:
        """The trajectory, sampled at each move rather than at a fixed rate, and the time the moves took."""
        return Recording(trajectory=self.trajectory, sim_time_s=self.sim_time_s - self._t0)

    def reset_estop(self) -> None:
        """Manual reset, like the physical button. Not exposed to the runtime."""
        self.estopped = False
        self.mode = "idle"

    # --- internals ---------------------------------------------------------
    def _record(self, name: str, **kw) -> None:
        self.calls.append((name, kw))

    def _sample(self) -> None:
        self.trajectory.append(
            {
                "t": round(self.sim_time_s - self._t0, 3),
                "robot": {"x": self.pose.x, "y": self.pose.y, "yaw": self.pose.yaw, "mode": self.mode},
                "battery_pct": round(self.battery_pct, 2),
            }
        )

    def _guard(self) -> None:
        """Every motion command checks the e-stop and the watchdog (safety layers S0/S1) before it acts."""
        if self.estopped:
            raise EstopEngaged("e-stop engaged: no motion command accepted")
        if self._watchdog_expired():
            self.blocked_by = "watchdog"
            raise WatchdogExpired("no heartbeat from the safety monitor: motion refused")

    def _need(self, capability: Capability) -> None:
        if capability not in self.capabilities:
            raise CapabilityMissing(f"this robot has no {capability}")

    def _watchdog_expired(self) -> bool:
        if self.watchdog_ms is None:
            return False
        return (self._clock() - self._last_heartbeat) * 1000 > self.watchdog_ms
