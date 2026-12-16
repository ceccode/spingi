"""A shift in MuJoCo (ADR-0032): the Go2 serves the yard's schedule, every mission an episode of its own, with its
frames and its times from zero, and transits to a dock away from where missions begin. With a timeline of events
(ADR-0035) an alarm interrupts the patrol in progress and the robot looks at the alarm's place."""

import json
from pathlib import Path

from spingi.core.events import EventLog
from spingi.shift import run_shift
from tests.conftest import transit_legs_through_obstacles


async def test_an_hour_of_the_yard_shift_gliding(tmp_path):
    report = await run_shift("yard_shift", 3600, mode="kinematic", runs_dir=tmp_path)
    assert (report.status, report.due, report.succeeded, report.transits) == ("completed", 4, 4, 0)
    assert report.battery_min_pct > report.floor_pct and report.late_max_s == 0.0
    for episode in report.episodes:
        folder = Path(episode.episode_dir)
        manifest = json.loads((folder / "manifest.json").read_text())
        first = json.loads((folder / "trajectory.jsonl").open().readline())
        assert manifest["status"] == "success" and first["t"] == 0.0 and 90.0 < manifest["sim_time_s"] < 110.0
        assert any((folder / "frames").iterdir())  # the camera's frames are written in the episode they belong to


async def test_a_dock_away_from_the_start_in_the_simulator(tmp_path):
    site = tmp_path / "gate_dock.yaml"
    site.write_text(
        "scene: yard_outdoor\nrobot: go2\ndock: yard_gate\nmissions: { patrol: { plan: yard_patrol } }\n"
        "triggers: [{ every: 15m, mission: patrol }]\n"
    )
    report = await run_shift(site, 1200, mode="kinematic", runs_dir=tmp_path / "runs")
    assert [(e.kind, e.mission, e.status) for e in report.episodes] == [
        ("mission", "patrol", "success"),
        ("transit", "yard_gate", "success"),
        ("transit", "dock", "success"),
        ("mission", "patrol", "success"),
        ("transit", "yard_gate", "success"),
    ]
    assert report.charges and all(c.to_pct > c.from_pct for c in report.charges)


async def test_an_hour_of_alarms_in_the_yard_gliding(tmp_path):
    report = await run_shift("yard_alarms", 3600, mode="kinematic", runs_dir=tmp_path, events="yard_alarms")
    assert (report.status, report.failed, report.refused) == ("completed", 0, 0)
    assert (len(report.events), report.answered, report.interrupted) == (3, 3, 3)
    places = {"cam_pump": "pump_A", "cam_dock_b": "dock_B", "cam_door": "door_C"}
    assert all(e.looked_at == places[e.data["camera"]] and e.to_look_s <= 120.0 for e in report.events)
    assert report.transits > 0 and transit_legs_through_obstacles(report) == []
    for episode in (e for e in report.episodes if e.interrupted_by):
        folder = Path(episode.episode_dir)  # the episode format as it was: aborted, and the reason in its last event
        manifest = json.loads((folder / "manifest.json").read_text())
        (end,) = [e.data for e in EventLog.read(folder / "events.jsonl") if e.kind == "run.end"]
        assert (manifest["status"], end["reason"]) == ("aborted", "preempted")
        assert manifest["steps_completed"] < manifest["steps_total"]
