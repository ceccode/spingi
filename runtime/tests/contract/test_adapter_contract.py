"""The same suite for every RobotAdapter and every robot profile: FakeAdapter, SimAdapter with the G1 and with the
Go2 today, the real robots' adapters from M4."""

import itertools
from pathlib import Path

import pytest

from spingi.adapters.fake import FakeAdapter
from spingi.core.ports import ALL_CAPABILITIES, CapabilityMissing, Frame, Recording, RobotAdapter
from spingi.core.types import Pose2D, Pose3D
from spingi.robots import GO2

ADAPTERS = {
    "fake": lambda: FakeAdapter(speed_cap=0.6),
    "fake-go2": lambda: FakeAdapter(speed_cap=0.6, capabilities=GO2.capabilities),
}

try:
    import mujoco  # noqa: F401

    if Path("sim/models/unitree_g1/g1.xml").exists():
        from spingi.adapters.sim_mujoco import SimAdapter

        ADAPTERS["sim"] = lambda: SimAdapter("sim/scenes/lab_small.yaml", speed_cap=0.6)
        ADAPTERS["sim-go2"] = lambda: SimAdapter("sim/scenes/lab_small.yaml", robot="go2", speed_cap=0.6)
except ImportError:
    pass


@pytest.fixture(params=list(ADAPTERS))
def adapter(request):
    return ADAPTERS[request.param]()


def test_implements_protocol(adapter):
    assert isinstance(adapter, RobotAdapter)


async def test_walk_to_reaches_pose_within_tolerance(adapter):
    target = Pose2D(x=1.0, y=0.5, yaw=0.0)
    await adapter.walk_to(target, max_speed=0.3)
    assert (await adapter.get_pose()).distance_to(target) <= 0.15


async def test_requested_speed_above_cap_is_clamped(adapter):
    await adapter.walk_to(Pose2D(x=0.5, y=0), max_speed=5.0)
    assert adapter.last_applied_speed is not None and adapter.last_applied_speed <= 0.6


async def test_stop_is_idempotent(adapter):
    await adapter.stop()
    await adapter.stop()


async def test_camera_returns_a_frame(adapter):
    frame = await adapter.get_camera()
    assert isinstance(frame, Frame) and frame.id


async def test_battery_in_range(adapter):
    assert 0.0 <= await adapter.get_battery() <= 100.0


async def test_estop_never_raises(adapter):
    await adapter.estop()


async def test_speed_limit_never_goes_up(adapter):
    assert adapter.set_speed_limit(0.3) == 0.3
    assert adapter.set_speed_limit(5.0) == 0.3
    await adapter.walk_to(Pose2D(x=0.3, y=0), max_speed=2.0)
    assert adapter.last_applied_speed <= 0.3


def test_capabilities_are_declared(adapter):
    assert adapter.capabilities and adapter.capabilities <= ALL_CAPABILITIES


async def test_gripper_reports_what_it_holds(adapter):
    if "arm" not in adapter.capabilities:
        pytest.skip("no arm")
    opened = await adapter.gripper("right", "open")
    assert opened.holding is False


async def test_a_missing_capability_raises_instead_of_pretending(adapter):
    if "arm" in adapter.capabilities:
        pytest.skip("has an arm")
    with pytest.raises(CapabilityMissing):
        await adapter.gripper("right", "close")
    with pytest.raises(CapabilityMissing):
        await adapter.move_arm("right", Pose3D(x=0.3, y=0.0, z=0.3), duration_s=0.1)


def test_clock_is_monotonic(adapter):
    a = adapter.clock.now()
    assert adapter.clock.now() >= a


async def test_waiting_passes_robot_time_and_charges_only_on_the_dock(adapter):
    """A robot that serves a shift waits between plans (ADR-0032). The fake's own clock is the wall clock, so here
    the time is read from its recording, which counts the time "as if"."""
    await adapter.walk_to(Pose2D(x=1.0, y=0.0, yaw=0.0), max_speed=0.5)
    low = await adapter.get_battery()
    before = adapter.recording().sim_time_s
    await adapter.wait(0.6)
    assert adapter.recording().sim_time_s == pytest.approx(before + 0.6, abs=1e-6)
    assert await adapter.get_battery() == low  # standing still away from the dock
    await adapter.wait(2.0, charging=True)
    assert await adapter.get_battery() == pytest.approx(min(100.0, low + 2.0 * adapter.charge_pct_per_s))


async def test_a_new_recording_starts_from_now(adapter, tmp_path):
    await adapter.walk_to(Pose2D(x=1.0, y=0.0, yaw=0.0), max_speed=0.5)
    await adapter.wait(5.0)
    adapter.begin_recording(tmp_path, None)
    assert adapter.recording().trajectory[0]["t"] == 0.0 and adapter.recording().sim_time_s == 0.0
    await adapter.walk_to(Pose2D(x=1.5, y=0.0, yaw=0.0), max_speed=0.5)
    rec = adapter.recording()
    assert abs(rec.trajectory[0]["robot"]["x"] - 1.0) <= 0.15  # it begins where the robot stands
    assert 0.5 < rec.sim_time_s < 5.0 and rec.trajectory[-1]["t"] == pytest.approx(rec.sim_time_s, abs=0.05)


async def test_the_recording_follows_the_robot_and_survives_closing_twice(adapter):
    await adapter.walk_to(Pose2D(x=0.5, y=0.0, yaw=0.0), max_speed=0.5)
    adapter.close()
    adapter.close()
    rec = adapter.recording()
    assert isinstance(rec, Recording) and rec.trajectory
    assert abs(rec.trajectory[-1]["robot"]["x"] - 0.5) <= 0.15
    assert rec.sim_time_s is not None and rec.sim_time_s > 0
    assert all(b["t"] >= a["t"] for a, b in itertools.pairwise(rec.trajectory))
