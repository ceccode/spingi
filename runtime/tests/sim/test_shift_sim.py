"""A shift in MuJoCo (ADR-0032): the Go2 serves the yard's schedule, every mission an episode of its own, with its
frames and its times from zero, and transits to a dock away from where missions begin."""

import json
from pathlib import Path

from spingi.shift import run_shift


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
