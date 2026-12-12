"""A shift on the fake robot (ADR-0032): one robot that stays, missions a schedule queues, a dock it charges on.
Hours pass in a fraction of a second: the fake's clock is its time as if it walked, and waiting moves it."""

import asyncio
import json
from pathlib import Path

import pytest
import yaml

from spingi.adapters.fake import FakeAdapter
from spingi.core.events import EventLog
from spingi.shift import ENERGY_MARGIN, check_site, run_shift
from spingi.sites import SiteError

SCENE = {
    "robot": {"pose": {"x": 0, "y": 0, "yaw": 0}},
    "locations": {
        "base": {"pose": {"x": 0, "y": 0}},
        "gate": {"pose": {"x": 10, "y": 0}},
        "far": {"pose": {"x": 30, "y": 0}},
        "charger": {"pose": {"x": 0, "y": 5}},
        "outside": {"pose": {"x": 0, "y": -20}},  # beyond the fence
    },
    "safety": {"geofence": {"x_min": -5, "x_max": 35, "y_min": -5, "y_max": 10}},
}
PLANS = {
    "round": [{"skill": "navigate", "params": {"to": "gate"}}, {"skill": "navigate", "params": {"to": "base"}}],
    "long": [{"skill": "navigate", "params": {"to": "far"}}, {"skill": "navigate", "params": {"to": "base"}}],
    "escape": [{"skill": "navigate", "params": {"to": "outside"}}, {"skill": "say", "params": {"text": "out"}}],
    "fetch": [{"skill": "detect", "params": {"cls": "box"}}],
}


@pytest.fixture
def work(tmp_path):
    """A working folder with the scene, the plans and a place for runs."""
    (tmp_path / "scenes").mkdir()
    (tmp_path / "scenes" / "site.yaml").write_text(yaml.safe_dump(SCENE))
    (tmp_path / "plans").mkdir()
    for name, steps in PLANS.items():
        deadline = {"deadline_s": 600} if name == "long" else {}
        plan = {"id": name, "steps": [{**s, **deadline} for s in steps]}
        (tmp_path / "plans" / f"{name}.yaml").write_text(yaml.safe_dump(plan))
    return tmp_path


def site(work: Path, robot: str = "go2", dock: str | None = None, floor: float = 20, **missions_and_triggers):
    missions = missions_and_triggers.get("missions", {"patrol": {"plan": "round"}})
    triggers = missions_and_triggers.get("triggers", [{"every": "10m", "mission": "patrol"}])
    raw = {"scene": "site", "robot": robot, "missions": missions, "triggers": triggers, "battery": {"floor_pct": floor}}
    if dock is not None:
        raw["dock"] = dock
    path = work / "sites" / "here.yaml"
    path.parent.mkdir(exist_ok=True)
    path.write_text(yaml.safe_dump(raw))
    return path


async def shift(work: Path, path: Path, hours: float = 1.0):
    return await run_shift(path, hours * 3600, mode="fake", runs_dir=work / "runs", root=work)


# --- checking a site ---------------------------------------------------------------------------------------------
def test_a_site_that_can_run_says_where_missions_begin_and_what_each_takes(work):
    check = check_site(site(work, missions={"patrol": {"plan": "round"}, "far_out": {"plan": "long"}},
                            triggers=[{"every": "10m", "mission": "patrol"}]), work)  # fmt: skip
    assert check.valid and check.errors == [] and (check.start, check.dock, check.robot) == ("base", "base", "go2")
    patrol = check.missions["patrol"]
    assert (patrol.plan_id, patrol.steps, patrol.walking_m) == ("round", 2, 20.0)
    assert patrol.need_pct == pytest.approx(20 * 0.5 * ENERGY_MARGIN)


def test_the_sample_site_can_run():
    check = check_site("yard_shift")
    assert check.valid and check.start == "dock" and 60 < check.missions["patrol"].walking_m < 70


def test_a_site_that_cannot_run_says_every_reason(work):
    scene = {**SCENE, "robot": {"pose": {"x": 3, "y": 3, "yaw": 0}}}
    (work / "scenes" / "nowhere.yaml").write_text(yaml.safe_dump(scene))
    path = site(work, robot="go2", dock="attic", missions={"patrol": {"plan": "round"}, "grab": {"plan": "fetch"}})
    raw = yaml.safe_load(path.read_text())
    path.write_text(yaml.safe_dump({**raw, "scene": "nowhere"}))
    check = check_site(path, work)
    assert not check.valid
    assert "scene: no location at the robot's start: missions begin there, add one" in check.errors
    assert "dock: no location 'attic' in the scene" in check.errors
    assert all(not e.startswith("missions.grab") for e in check.errors)  # the go2 can detect: fetch is valid


def test_a_mission_the_robot_cannot_run_or_a_charge_cannot_carry_is_refused(work):
    huge = PLANS["long"] * 6  # a walk of 360 m: 216 % of a charge with the margin
    (work / "plans" / "huge.yaml").write_text(yaml.safe_dump({"id": "huge", "steps": huge}))
    (work / "plans" / "carry.yaml").write_text(yaml.safe_dump(
        {"id": "carry", "steps": [{"skill": "pick", "params": {"object_id": "box_1"}}]}))  # fmt: skip
    check = check_site(site(work, missions={"huge": {"plan": "huge"}, "carry": {"plan": "carry"}},
                            triggers=[{"every": "1h", "mission": "huge"}]), work)  # fmt: skip
    assert any(e.startswith("missions.huge: needs about 216 % of a charge") for e in check.errors), check.errors
    assert any(e.startswith("missions.carry: ") and "pick" in e for e in check.errors), check.errors


def test_a_mission_must_fit_a_charge_with_the_walk_from_the_dock_and_back(work):
    """From its dock a mission takes the walk to where missions begin, its own legs and the walk back: 3 + 72 + 3 %
    here. The shift charges for all three, so a check that counted the dock once would pass a mission it cannot
    charge for."""
    (work / "plans" / "double.yaml").write_text(yaml.safe_dump({"id": "double", "steps": PLANS["long"] * 2}))
    check = check_site(site(work, dock="charger", floor=23, missions={"patrol": {"plan": "double"}}), work)
    assert check.errors == [
        "missions.patrol: needs about 78 % of a charge with the walk from the dock and back, more than the 77 % "
        "above the floor: split it, or lower battery.floor_pct"
    ]
    assert check_site(site(work, dock="charger", floor=21, missions={"patrol": {"plan": "double"}}), work).valid


def test_a_dock_without_a_way_back_is_refused(work):
    box_in = [  # a wall between the base and the charger, and one each side of the charger
        {"x": 0, "y": 2.5, "w": 12, "d": 0.3, "h": 2},
        {"x": -3.5, "y": 6, "w": 0.3, "d": 8, "h": 2},
        {"x": 3.5, "y": 6, "w": 0.3, "d": 8, "h": 2},
    ]
    walled = {**SCENE, "obstacles": box_in}
    (work / "scenes" / "site.yaml").write_text(yaml.safe_dump(walled))
    check = check_site(site(work, dock="charger"), work)
    assert check.errors == ["dock: no way between 'base', where missions begin, and the dock 'charger'"]


async def test_a_site_that_cannot_run_raises_before_a_robot_is_opened(work):
    with pytest.raises(SiteError, match="dock: no location 'attic'"):
        await shift(work, site(work, dock="attic"))
    assert not (work / "runs").exists()


# --- the schedule ------------------------------------------------------------------------------------------------
async def test_missions_run_when_due_and_each_leaves_an_episode_that_starts_at_zero(work):
    report = await shift(work, site(work))
    assert (report.status, report.due, report.started, report.succeeded, report.transits) == ("completed", 6, 6, 6, 0)
    assert [e.start_s for e in report.episodes] == [0.0, 600.0, 1200.0, 1800.0, 2400.0, 3000.0]
    assert report.late_max_s == 0.0 and report.ok
    second = Path(report.episodes[1].episode_dir)
    rows = [json.loads(line) for line in (second / "trajectory.jsonl").open()]
    manifest = json.loads((second / "manifest.json").read_text())
    events = EventLog.read(second / "events.jsonl")
    assert rows[0]["t"] == 0.0 and manifest["sim_time_s"] == pytest.approx(40.0)  # 20 m at 0.5 m/s
    assert events[0].data["sim_t"] == 0.0 and manifest["status"] == "success" and manifest["plan_id"] == "round"
    assert second.parent == Path(report.shift_dir) and (second.parent / "shift.json").is_file()


async def test_times_that_do_not_add_up_exactly_still_reach_the_next_mission(work):
    """At 0.3 m/s a round takes 66.67 s, and the wait after it is a sum of steps that falls a hair short of the next
    mission's time: the mission is due all the same, and the shift does not wait for nothing forever."""
    slow = [{**s, "params": {**s["params"], "max_speed": 0.3}} for s in PLANS["round"]]
    (work / "plans" / "round.yaml").write_text(yaml.safe_dump({"id": "round", "steps": slow}))
    report = await asyncio.wait_for(shift(work, site(work, dock="charger")), timeout=20)
    assert (report.due, report.succeeded) == (6, 6)
    missions = [e for e in report.episodes if e.kind == "mission"]
    assert [(e.due_s, e.start_s) for e in missions[1:3]] == [(600.0, 610.0), (1200.0, 1210.0)]
    assert report.late_max_s == 10.0  # the walk from the dock, 5 m at 0.5 m/s, comes after the mission is due


async def test_the_robot_charges_on_its_dock_while_it_waits(work):
    report = await shift(work, site(work))
    first, second = report.episodes[:2]
    assert first.battery_end_pct == pytest.approx(90.0) and second.battery_start_pct == 100.0
    charge = report.charges[0]
    assert (charge.start_s, charge.end_s, charge.from_pct, charge.to_pct) == (40.0, 600.0, 90.0, 100.0)


async def test_a_mission_still_waiting_is_not_queued_twice_and_priority_decides(work):
    path = site(work, missions={"patrol": {"plan": "round", "priority": 1}, "far_out": {"plan": "long", "priority": 5}},
                triggers=[{"every": "1m", "mission": "patrol"}, {"every": "1h", "mission": "far_out"}])  # fmt: skip
    report = await shift(work, path, hours=0.05)  # 3 minutes
    order = [(e.mission, e.due_s, e.start_s) for e in report.episodes]
    assert order[0] == ("far_out", 0.0, 0.0)  # due with the patrol, first by priority: 120 s
    assert order[1] == ("patrol", 0.0, 120.0)  # due at 0, at 60 and at 120: queued once
    assert report.merged == 2 and report.late_max_s == 120.0


async def test_a_dock_away_from_where_missions_begin_is_reached_and_left_by_transits(work):
    report = await shift(work, site(work, dock="charger"), hours=0.25)  # due at 0 and at 600
    kinds = [(e.kind, e.mission, e.plan_id, e.status) for e in report.episodes]
    assert kinds == [
        ("mission", "patrol", "round", "success"),
        ("transit", "charger", "transit_to_charger", "success"),
        ("transit", "base", "transit_to_base", "success"),
        ("mission", "patrol", "round", "success"),
        ("transit", "charger", "transit_to_charger", "success"),
    ]
    transit = yaml.safe_load((Path(report.shift_dir) / "plans" / "transit_to_base.yaml").read_text())
    assert transit["steps"][0]["skill"] == "navigate" and transit["steps"][0]["params"]["to"] == "base"
    assert report.charges and report.charges[0].from_pct < report.charges[0].to_pct


async def test_a_mission_that_needs_more_charge_waits_for_it_on_the_dock(work):
    path = site(work, missions={"far_out": {"plan": "long"}}, triggers=[{"every": "4m", "mission": "far_out"}])
    report = await shift(work, path, hours=0.2)  # due at 0, 4, 8 minutes: 30 % each, 6 % back in 2 minutes
    late = [e.late_s for e in report.episodes]
    assert late[:2] == [0.0, 0.0] and late[2] > 60.0
    assert report.battery_min_pct >= report.floor_pct and report.succeeded == 3
    kinds = [e.kind for e in EventLog.read(Path(report.shift_dir) / "shift.jsonl")]
    assert "mission.waits_for_charge" in kinds


async def test_an_estop_ends_the_shift_and_what_was_waiting_did_not_start(work):
    path = site(work, missions={"patrol": {"plan": "round"}, "stray": {"plan": "escape", "priority": 9}},
                triggers=[{"every": "10m", "mission": "patrol"}, {"every": "10m", "mission": "stray"}])  # fmt: skip
    report = await shift(work, path)
    assert report.status == "estop" and "e-stopped" in report.reason
    assert [(e.mission, e.status) for e in report.episodes] == [("stray", "estop"), ("patrol", "not_started")]
    assert report.not_started == 1 and not report.ok


async def test_a_stop_asked_during_a_mission_ends_the_shift_too(work, monkeypatch):
    """A cancellation that lands in a mission is taken by the run, which ends as aborted and stops the robot. The
    shift ends with it: it used to serve the rest of its hours, one mission after the other."""
    walk_to, asked = FakeAdapter.walk_to, []

    async def walk_and_stop(self, pose, max_speed):
        if not asked:
            asked.append(task.cancel())
        await walk_to(self, pose, max_speed)

    monkeypatch.setattr(FakeAdapter, "walk_to", walk_and_stop)
    task = asyncio.ensure_future(shift(work, site(work)))
    report = await task
    assert (report.status, report.reason) == ("aborted", "operator stop") and not report.ok
    assert [(e.mission, e.status, e.reason) for e in report.episodes] == [("patrol", "aborted", "operator stop")]
    assert report.ended_s < 600  # the next patrol, due after ten minutes, did not start
    assert json.loads((Path(report.shift_dir) / "shift.json").read_text())["status"] == "aborted"


async def test_a_robot_that_cannot_get_back_is_stranded_and_the_shift_ends(work):
    """The fake walks through walls, so a plan can leave it in a walled pocket. With no way back over clear legs the
    robot is stranded: the shift stops instead of trying mission after mission on a robot that cannot get there."""
    walls = [  # the four sides of the pocket
        {"x": 20, "y": 5.5, "w": 4, "d": 0.3, "h": 2},
        {"x": 18, "y": 7.5, "w": 0.3, "d": 3, "h": 2},
        {"x": 22, "y": 7.5, "w": 0.3, "d": 3, "h": 2},
        {"x": 20, "y": 9, "w": 4, "d": 0.3, "h": 2},
    ]
    places = {**SCENE["locations"], "pocket": {"pose": {"x": 20, "y": 7}}}
    (work / "scenes" / "site.yaml").write_text(yaml.safe_dump({**SCENE, "locations": places, "obstacles": walls}))
    intrude = {"id": "intrude", "steps": [{"skill": "navigate", "params": {"to": "pocket"}, "deadline_s": 200}]}
    (work / "plans" / "intrude.yaml").write_text(yaml.safe_dump(intrude))
    path = site(work, missions={"in": {"plan": "intrude"}}, triggers=[{"every": "10m", "mission": "in"}])
    report = await shift(work, path)
    assert report.status == "stranded" and report.reason.startswith("no way to 'base' from where the robot stands")
    assert [(e.mission, e.status) for e in report.episodes] == [("in", "success")]  # the next ones were never due
    kinds = [e.kind for e in EventLog.read(Path(report.shift_dir) / "shift.jsonl")]
    assert "transit.refused" in kinds and not report.ok


async def test_the_shift_record_lists_what_happened_in_order(work):
    report = await shift(work, site(work, dock="charger"), hours=0.25)
    kinds = [e.kind for e in EventLog.read(Path(report.shift_dir) / "shift.jsonl")]
    assert kinds[0] == "shift.start" and kinds[-1] == "shift.end"
    assert kinds.index("mission.due") < kinds.index("mission.start") < kinds.index("mission.end")
    assert "charge" in kinds and "safety.armed" in kinds  # a monitor watches while the robot waits
    saved = json.loads((Path(report.shift_dir) / "shift.json").read_text())
    assert saved["shift_id"] == report.shift_id and saved["succeeded"] == 2 and saved["ok"] is True
    assert (Path(report.shift_dir) / "site.yaml").read_text() == (work / "sites" / "here.yaml").read_text()


async def test_a_shift_lasts_a_positive_time_in_a_known_mode(work):
    with pytest.raises(ValueError, match="positive time"):
        await run_shift(site(work), 0, mode="fake", runs_dir=work / "runs", root=work)
    with pytest.raises(ValueError, match="unknown mode 'warp'"):
        await run_shift(site(work), 60, mode="warp", runs_dir=work / "runs", root=work)
