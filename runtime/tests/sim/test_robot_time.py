"""Safety and deadlines run on robot time: simulated time in MuJoCo, so a fast simulation is checked as often as
the real robot would be, and nothing spins while the run waits."""

import asyncio
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from spingi.adapters.sim_mujoco import SimAdapter
from spingi.adapters.sim_mujoco import adapter as sim_adapter
from spingi.core.events import EventLog
from spingi.core.human import ScriptedHuman
from spingi.core.plan import Step, TaskPlan
from spingi.core.types import Pose2D
from spingi.safety import SafetyLimits, SafetyMonitor
from spingi.session import SessionConfig, run_session

LAB = Path("sim/scenes/lab_small.yaml")


async def test_watchdog_counts_simulated_time():
    adapter = SimAdapter(LAB, watchdog_ms=100)  # no heartbeat at all
    await adapter.walk_to(Pose2D(x=3.0, y=0.0), max_speed=0.5)
    assert adapter.blocked_by == "watchdog"
    assert 0.1 <= adapter.sim_time_s < 0.2 and adapter.pose.x < 0.1
    adapter.close()


async def test_monitor_heartbeats_keep_a_long_walk_alive():
    adapter = SimAdapter(LAB, watchdog_ms=300)
    monitor = SafetyMonitor(adapter, EventLog(run_id="r"), SafetyLimits(), period_s=0.1)
    await monitor.start()
    await adapter.walk_to(Pose2D(x=3.0, y=0.0), max_speed=0.5)
    await monitor.stop()
    assert adapter.blocked_by is None and abs(adapter.pose.x - 3.0) < 1e-6
    assert monitor.checks >= 25  # one check per 0.2 simulated seconds over a 6 s walk
    adapter.close()


async def test_monitor_does_not_spin_while_the_robot_is_idle():
    adapter = SimAdapter(LAB)
    monitor = SafetyMonitor(adapter, EventLog(run_id="r"), SafetyLimits(), period_s=0.1)
    await monitor.start()
    cpu0, wall0 = time.process_time(), time.monotonic()
    await asyncio.sleep(0.3)  # simulated time does not advance: the monitor must sleep, not poll
    cpu, checks = time.process_time() - cpu0, monitor.checks
    await monitor.stop()
    assert checks == 1 and cpu < 0.1, (checks, cpu, time.monotonic() - wall0)
    adapter.close()


async def test_plan_deadline_is_in_robot_time(tmp_path):
    plan = TaskPlan(
        id="tight",
        deadline_s=5,
        steps=[Step(skill="navigate", params={"to": "workstation_B"}), Step(skill="say", params={"text": "late"})],
    )
    plan_file = tmp_path / "tight.yaml"
    import yaml

    plan_file.write_text(yaml.safe_dump(plan.model_dump()))
    cfg = SessionConfig(plan=plan_file, scene=LAB, adapter="sim", runs_dir=tmp_path)
    result = await run_session(cfg, ScriptedHuman())
    # The walk needs ~12 s of robot time; the 5 s budget stops the robot during the step, not after it.
    assert result.status == "deadline" and result.steps_completed == 0
    assert result.sim_time_s is not None and result.sim_time_s < 5.8


async def test_turning_into_an_obstacle_stops_instead_of_spinning(monkeypatch):
    adapter = SimAdapter(LAB)
    original = adapter._try_move

    def blocked_when_turning(new):
        if new.x == adapter.pose.x and new.y == adapter.pose.y and new.yaw != adapter.pose.yaw:
            adapter.blocked_by = "obs_test"
            return False
        return original(new)

    monkeypatch.setattr(adapter, "_try_move", blocked_when_turning)
    await adapter.walk_to(Pose2D(x=0.5, y=0, yaw=1.57), max_speed=0.5)
    assert adapter.blocked_by == "obs_test" and adapter.mode == "idle"
    assert adapter.ticks < 100  # walked 0.5 m (50 ticks), then stopped at the first blocked turn step
    adapter.close()


COST_S = 0.005  # what the machine of these tests takes to compute a step


def wall_clock(monkeypatch) -> tuple[list[float], list[float]]:
    """A wall clock for real time: a sleep moves it by what was asked and by the computing of the step after it.
    Its reading and the sleeps asked."""
    wall, slept, yield_now = [100.0], [], asyncio.sleep

    async def sleep(seconds):
        slept.append(seconds)
        wall[0] += seconds + COST_S
        await yield_now(0)

    monkeypatch.setattr(sim_adapter, "time", SimpleNamespace(monotonic=lambda: wall[0]))
    monkeypatch.setattr(asyncio, "sleep", sleep)
    return wall, slept


async def test_in_real_time_a_walk_and_a_wait_take_on_the_wall_clock_what_they_take_on_the_robots(monkeypatch):
    wall, _ = wall_clock(monkeypatch)
    adapter = SimAdapter(LAB, realtime=True)
    began = wall[0]
    await adapter.walk_to(Pose2D(x=1.0, y=0.0), max_speed=0.5)
    assert adapter.sim_time_s >= 2.0  # a hundred ticks: a quarter more on the wall clock if each were slept whole
    assert wall[0] - began - adapter.sim_time_s == pytest.approx(COST_S, abs=1e-6)  # only the last computing
    await adapter.wait(1.0)  # four steps of a quarter of a second
    assert adapter.sim_time_s >= 3.0 and wall[0] - began - adapter.sim_time_s == pytest.approx(COST_S, abs=1e-6)
    adapter.close()


async def test_in_real_time_a_short_pause_is_recovered_and_a_long_one_is_given_up(monkeypatch):
    wall, slept = wall_clock(monkeypatch)
    adapter = SimAdapter(LAB, realtime=True)
    began = wall[0]
    await adapter.walk_to(Pose2D(x=0.5, y=0.0), max_speed=0.5)
    wall[0] += SimAdapter.MAX_BEHIND_S / 2  # the next ticks sleep less, until the two clocks meet again
    await adapter.walk_to(Pose2D(x=1.0, y=0.0), max_speed=0.5)
    assert wall[0] - began - adapter.sim_time_s == pytest.approx(COST_S, abs=1e-6)
    wall[0] += 3.0  # a camera frame drawn, a person who answers: a robot that sprinted to recover it would be wrong
    del slept[:]
    await adapter.walk_to(Pose2D(x=1.5, y=0.0), max_speed=0.5)
    assert slept[0] == 0.0 and slept[1:] == pytest.approx([adapter.dt - COST_S] * (len(slept) - 1))
    # the pause stays, less the tick that passed in it
    assert wall[0] - began - adapter.sim_time_s == pytest.approx(3.0 + 2 * COST_S - adapter.dt, abs=1e-6)
    adapter.close()
