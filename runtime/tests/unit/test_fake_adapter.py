import pytest

from spingi.adapters.fake import EstopEngaged, FakeAdapter
from spingi.core.types import Pose2D


async def test_speed_is_clamped_to_cap():
    adapter = FakeAdapter(speed_cap=0.5)
    await adapter.walk_to(Pose2D(x=1, y=0), max_speed=2.0)
    assert adapter.last_applied_speed == 0.5


async def test_estop_blocks_motion_until_manual_reset():
    adapter = FakeAdapter()
    await adapter.estop()
    with pytest.raises(EstopEngaged):
        await adapter.walk_to(Pose2D(x=1, y=0), max_speed=0.5)
    adapter.reset_estop()
    await adapter.walk_to(Pose2D(x=1, y=0), max_speed=0.5)
    assert adapter.pose.x == 1


async def test_watchdog_refuses_any_motion_without_heartbeat():
    from spingi.adapters.fake import WatchdogExpired
    from spingi.core.types import Pose3D

    t = [0.0]
    adapter = FakeAdapter(watchdog_ms=200, clock=lambda: t[0])
    t[0] = 0.5  # 500 ms without heartbeat
    with pytest.raises(WatchdogExpired):
        await adapter.walk_to(Pose2D(x=5, y=0), max_speed=0.5)
    with pytest.raises(WatchdogExpired):
        await adapter.move_arm("right", Pose3D(x=0, y=0, z=1), duration_s=1)
    with pytest.raises(WatchdogExpired):
        await adapter.gripper("right", "close")
    assert adapter.pose.x == 0 and adapter.blocked_by == "watchdog"


async def test_heartbeat_keeps_robot_alive():
    t = [0.0]
    adapter = FakeAdapter(watchdog_ms=200, clock=lambda: t[0])
    t[0] = 0.5
    await adapter.heartbeat()
    await adapter.walk_to(Pose2D(x=5, y=0), max_speed=0.5)
    assert adapter.pose.x == 5


async def test_battery_drains_with_distance():
    adapter = FakeAdapter(battery_pct=100, battery_drain_per_m=2.0)
    await adapter.walk_to(Pose2D(x=10, y=0), max_speed=0.5)
    assert adapter.battery_pct == 80


async def test_the_battery_figures_are_the_profiles():
    from spingi.robots import Battery

    adapter = FakeAdapter()
    assert (adapter.battery_drain_per_m, adapter.charge_pct_per_s) == (Battery().drain_pct_per_m, 0.05)


async def test_a_simulated_clock_is_the_time_as_if_and_hours_pass_at_once():
    import time

    adapter = FakeAdapter(simulated_time=True, watchdog_ms=500)
    await adapter.walk_to(Pose2D(x=5, y=0), max_speed=0.5)
    assert adapter.clock.now() == pytest.approx(10.0)  # 5 m at 0.5 m/s
    started = time.perf_counter()
    await adapter.wait(3600.0)
    assert adapter.clock.now() == pytest.approx(3610.0) and time.perf_counter() - started < 2.0


async def test_with_a_simulated_clock_the_safety_monitor_keeps_the_watchdog_fed():
    """The watchdog counts the time "as if": after a walk or an hour of waiting the monitor has beaten again before
    the next command, so the robot is not refused."""
    from spingi.core.events import EventLog
    from spingi.safety import SafetyMonitor
    from spingi.safety.limits import SafetyLimits

    adapter = FakeAdapter(simulated_time=True, watchdog_ms=500)
    monitor = SafetyMonitor(adapter, EventLog("r-test"), SafetyLimits(), period_s=0.1)
    await monitor.start()
    try:
        await adapter.walk_to(Pose2D(x=5, y=0), max_speed=0.5)
        await adapter.walk_to(Pose2D(x=0, y=0), max_speed=0.5)
        await adapter.wait(3600.0, charging=True)
        await adapter.walk_to(Pose2D(x=1, y=0), max_speed=0.5)
    finally:
        await monitor.stop()
    assert adapter.pose.x == 1 and adapter.blocked_by is None and monitor.checks > 3600


async def test_without_a_simulated_clock_the_robot_time_stays_the_wall_clock():
    from spingi.core.clock import WallClock

    adapter = FakeAdapter()
    await adapter.walk_to(Pose2D(x=5, y=0), max_speed=0.5)
    assert isinstance(adapter.clock, WallClock) and adapter.sim_time_s == pytest.approx(10.0)
