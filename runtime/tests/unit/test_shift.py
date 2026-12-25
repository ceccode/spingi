"""A shift on the fake robot (ADR-0032): one robot that stays, missions a schedule queues, a dock it charges on.
Hours pass in a fraction of a second: the fake's clock is its time as if it walked, and waiting moves it."""

import asyncio
import itertools
import json
import threading
from pathlib import Path

import pytest
import yaml

from spingi.adapters.fake import FakeAdapter
from spingi.core.events import EventLog
from spingi.feed import EventFeed
from spingi.shift import ENERGY_MARGIN, _Shift, check_site, run_shift
from spingi.sites import SiteError
from spingi.timeline import TimelineError, parse_timeline
from tests.conftest import transit_legs_not_to_walk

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


def test_a_dock_up_a_step_the_robot_does_not_take_is_refused(work):
    """The way to the dock is one the site's robot can walk (ADR-0036): a curb of 10 cm is a step for the Go2 and
    an edge too high for the G1."""
    curb = {"extent": SCENE["safety"]["geofence"], "raised": [{"x": [-2, 2], "y": [3, 7], "height_m": 0.10}]}
    (work / "scenes" / "site.yaml").write_text(yaml.safe_dump({**SCENE, "terrain": curb}))
    assert check_site(site(work, dock="charger"), work).valid
    check = check_site(site(work, robot="g1", dock="charger"), work)
    assert check.errors == ["dock: no way between 'base', where missions begin, and the dock 'charger'"]


async def test_a_site_that_cannot_run_raises_before_a_robot_is_opened(work):
    with pytest.raises(SiteError, match="dock: no location 'attic'"):
        await shift(work, site(work, dock="attic"))
    assert not (work / "runs").exists()


async def test_a_confined_site_names_only_files_of_the_working_folder_and_samples(work):
    """ADR-0038: a caller that passes on a site it did not write holds it, and every file it names, to the working
    folder. Unconfined, as on the command line, the same site can run."""
    elsewhere = work.parent / f"{work.name}-elsewhere"
    elsewhere.mkdir()
    for folder, name in (("scenes", "site"), ("plans", "round")):
        (elsewhere / f"{name}.yaml").write_text((work / folder / f"{name}.yaml").read_text())
    path = site(work, missions={"patrol": {"plan": str(elsewhere / "round.yaml")}, "near": {"plan": "round"}})
    path.write_text(path.read_text().replace("scene: site", f"scene: {elsewhere / 'site.yaml'}"))
    assert check_site(path, work).valid
    check = check_site(path, work, confined=True)
    assert check.errors == [f"scene: '{elsewhere / 'site.yaml'}' is outside the working folder {work.resolve()}"]

    beside = f"../{elsewhere.name}/round.yaml"
    path = site(work, missions={"patrol": {"plan": beside}, "near": {"plan": "round"}})
    assert check_site(path, work, confined=True).errors == [
        f"missions.patrol: '{beside}' is outside the working folder {work.resolve()}"
    ]

    outside = elsewhere / "here.yaml"
    outside.write_text(site(work).read_text())
    assert check_site(outside, work, confined=True).errors == [
        f"'{outside}' is outside the working folder {work.resolve()}"
    ]
    (elsewhere / "night.yaml").write_text("events: []\n")
    with pytest.raises(TimelineError, match=r"night\.yaml' is outside the working folder"):
        await run_shift(site(work), 60, mode="fake", runs_dir=work / "runs", root=work,
                        events=elsewhere / "night.yaml", confined=True)  # fmt: skip
    with pytest.raises(SiteError, match="is outside the working folder"):
        await run_shift(outside, 60, mode="fake", runs_dir=work / "runs", root=work, confined=True)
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


async def test_a_transit_leaves_a_raised_area_by_its_ramp_and_not_off_its_side(work):
    """ADR-0036: the mission ends up a ramp, on a raised area 45 cm above the dock beside it. The straight leg to
    the dock clears every obstacle and goes off the side: the transit walks down the ramp and around instead."""
    ground = {
        "extent": SCENE["safety"]["geofence"],
        "ramps": [{"x": [3, 6], "y": [-1, 1], "from_m": 0.0, "to_m": 0.45, "along": "x"}],
        "raised": [{"x": [6, 9], "y": [-1, 1], "height_m": 0.45}],
    }
    on_it, beside_it = {"pose": {"x": 7, "y": 0}}, {"pose": {"x": 7, "y": -4}}
    places = {"base": SCENE["locations"]["base"], "top": on_it, "below": beside_it}
    (work / "scenes" / "site.yaml").write_text(yaml.safe_dump({**SCENE, "locations": places, "terrain": ground}))
    (work / "plans" / "up.yaml").write_text(yaml.safe_dump(
        {"id": "up", "steps": [{"skill": "navigate", "params": {"to": "top"}}]}))  # fmt: skip
    path = site(work, dock="below", missions={"up": {"plan": "up"}}, triggers=[{"every": "1h", "mission": "up"}])
    report = await shift(work, path, hours=0.5)
    assert [(e.kind, e.mission, e.status) for e in report.episodes] == [
        ("mission", "up", "success"),
        ("transit", "below", "success"),
    ]
    transit = yaml.safe_load((Path(report.shift_dir) / "plans" / "transit_to_below.yaml").read_text())
    assert (transit["steps"][0]["params"]["via"], transit["steps"][0]["params"]["to"]) == (["base"], "below")
    assert transit_legs_not_to_walk(report) == []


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


# --- events: an alarm becomes a mission that can interrupt the one in progress (ADR-0035) ------------------------
# The fake walks 0.5 m/s. `walk` is a patrol of four legs that end 20, 60, 100 and 120 s after its start; `look_gate`
# reaches the gate after 20 s, looks and comes back; `look_far` reaches `far` after 60 s.
ALARM_PLANS = {
    "walk": [{"skill": "navigate", "params": {"to": place}} for place in ("gate", "far", "gate", "base")],
    "look_gate": [
        {"skill": "navigate", "params": {"to": "gate"}},
        {"skill": "inspect", "params": {"target": "gate"}},
        {"skill": "navigate", "params": {"to": "base"}},
    ],
    "look_far": [
        {"skill": "navigate", "params": {"to": "far"}},
        {"skill": "inspect", "params": {"target": "far"}},
        {"skill": "navigate", "params": {"to": "base"}},
    ],
}
ALARM_MISSIONS = {
    "patrol": {"plan": "walk", "priority": 1},
    "check_gate": {"plan": "look_gate", "priority": 5},
    "check_far": {"plan": "look_far", "priority": 5},
}
ALARM_TRIGGERS = [
    {"every": "10m", "mission": "patrol"},
    {"on": "alarm", "where": {"camera": "cam_gate"}, "mission": "check_gate"},
    {"on": "alarm", "where": {"camera": "cam_far"}, "mission": "check_far"},
]


def alarm(at: float, camera: str) -> dict:
    return {"at": at, "name": "alarm", "data": {"camera": camera}}


def alarm_site(work: Path, missions: dict | None = None, triggers: list | None = None, **site_keys) -> Path:
    for name, steps in ALARM_PLANS.items():
        plan = {"id": name, "steps": [{**s, "deadline_s": 600} for s in steps]}
        (work / "plans" / f"{name}.yaml").write_text(yaml.safe_dump(plan))
    return site(work, missions=missions or ALARM_MISSIONS, triggers=triggers or ALARM_TRIGGERS, **site_keys)


async def alarms(work: Path, path: Path, events: list[dict], seconds: float = 900.0, **timeline):
    happening = parse_timeline({"events": events, **timeline})
    return await run_shift(path, seconds, mode="fake", runs_dir=work / "runs", root=work, events=happening)


def told(report) -> list[tuple]:
    return [(e.kind, e.mission, e.status, e.start_s) for e in report.episodes]


def shift_log(report) -> list:
    return EventLog.read(Path(report.shift_dir) / "shift.jsonl")


async def test_an_alarm_while_the_robot_waits_on_its_dock_starts_its_mission_at_once(work):
    report = await alarms(work, alarm_site(work), [alarm(300, "cam_gate")])
    assert told(report) == [
        ("mission", "patrol", "success", 0.0),
        ("mission", "check_gate", "success", 300.0),
        ("mission", "patrol", "success", 600.0),
    ]
    (event,) = report.events
    assert (event.id, event.name, event.data, event.at_s, event.received_s) == (
        "e1", "alarm", {"camera": "cam_gate"}, 300.0, 300.0,
    )  # fmt: skip
    assert (event.mission, event.outcome, event.merged) == ("check_gate", "answered", False)
    assert (event.start_s, event.look_s, event.to_look_s, event.looked_at) == (300.0, 320.0, 20.0, "gate")
    assert event.runs == [report.episodes[1].run_id] and report.episodes[1].cause == "event"
    assert (report.answered, report.to_look_median_s, report.to_look_p95_s, report.to_look_max_s) == (
        1,
        20.0,
        20.0,
        20.0,
    )
    assert (report.due, report.interrupted, report.failed, report.ok) == (3, 0, 0, True)


async def test_an_alarm_during_a_patrol_interrupts_it_between_two_steps_never_inside_one(work):
    """The alarm falls 30 s into the patrol, inside its second leg, which ends at 60 s. The patrol ends there, as
    aborted with the reason preempted; the robot walks back to where missions begin, 60 s, then goes to look. The
    patrol is not resumed: the next one on the schedule replaces it."""
    report = await alarms(work, alarm_site(work), [alarm(30, "cam_gate")])
    assert told(report) == [
        ("mission", "patrol", "aborted", 0.0),
        ("transit", "base", "success", 60.0),
        ("mission", "check_gate", "success", 120.0),
        ("mission", "patrol", "success", 600.0),
    ]
    patrol, _, check, _ = report.episodes
    assert (patrol.reason, patrol.interrupted_by, patrol.end_s, patrol.cause) == (
        "preempted",
        "check_gate",
        60.0,
        "schedule",
    )
    manifest = json.loads((Path(patrol.episode_dir) / "manifest.json").read_text())
    assert (manifest["status"], manifest["steps_completed"], manifest["steps_total"]) == ("aborted", 2, 4)
    run_end = [e for e in EventLog.read(Path(patrol.episode_dir) / "events.jsonl") if e.kind == "run.end"]
    assert run_end[0].data["reason"] == "preempted"  # the episode format has no new status for it
    (event,) = report.events
    assert (event.received_s, event.start_s, event.look_s, event.to_look_s) == (60.0, 120.0, 140.0, 110.0)
    assert check.events == ["e1"] and check.late_s == 90.0
    assert (report.interrupted, report.failed, report.succeeded, report.started, report.ok) == (1, 0, 2, 3, True)


async def test_the_record_says_what_happened_to_every_event_and_mission_in_order(work):
    (work / "events").mkdir()
    (work / "events" / "night.yaml").write_text(yaml.safe_dump({"events": [alarm(30, "cam_gate")]}))
    report = await run_shift(alarm_site(work), 900, mode="fake", runs_dir=work / "runs", root=work, events="night")
    log = shift_log(report)
    kinds = [e.kind for e in log if e.kind.startswith(("event.", "mission."))]
    assert kinds == [
        "mission.due", "mission.start",  # the patrol
        "event.received", "mission.queued", "mission.interrupted", "mission.end",
        "mission.start", "mission.end",  # the transit back to where missions begin
        "mission.start", "event.answered", "mission.end",  # the check
        "mission.due", "mission.start", "mission.end",  # the next patrol
    ]  # fmt: skip
    interrupted = next(e for e in log if e.kind == "mission.interrupted")
    assert (interrupted.data["mission"], interrupted.data["by"], interrupted.data["sim_t"]) == (
        "patrol",
        "check_gate",
        60.0,
    )
    queued = next(e for e in log if e.kind == "mission.queued")
    assert (queued.data["mission"], queued.data["event"], queued.data["priority"]) == ("check_gate", "e1", 5)
    saved = json.loads((Path(report.shift_dir) / "shift.json").read_text())
    assert saved["events"][0]["to_look_s"] == 110.0 and saved["episodes"][0]["interrupted_by"] == "check_gate"
    assert (saved["seed"], saved["interrupted"], saved["answered"], saved["to_look_p95_s"]) == (0, 1, 1, 110.0)
    assert yaml.safe_load((Path(report.shift_dir) / "events.yaml").read_text())["events"][0]["at"] == 30


async def test_a_mission_of_the_same_priority_waits_for_the_running_one_to_end(work):
    missions = {**ALARM_MISSIONS, "check_gate": {"plan": "look_gate", "priority": 1}}
    report = await alarms(work, alarm_site(work, missions=missions), [alarm(30, "cam_gate")])
    assert told(report)[:2] == [("mission", "patrol", "success", 0.0), ("mission", "check_gate", "success", 120.0)]
    assert report.interrupted == 0 and report.events[0].to_look_s == 110.0


async def test_an_interrupted_alarm_mission_goes_back_in_the_queue_from_its_start(work):
    """`check_far` is on its first leg when a more urgent alarm arrives: it gives way at 360 s, before its look, and
    runs again from its start after the urgent one. Its event waited from 300 s to the look of the second run."""
    missions = {**ALARM_MISSIONS, "check_gate": {"plan": "look_gate", "priority": 9}}
    triggers = [{"every": "10m", "first": "1h", "mission": "patrol"}, *ALARM_TRIGGERS[1:]]  # no patrol in this one
    path = alarm_site(work, missions=missions, triggers=triggers)
    report = await alarms(work, path, [alarm(300, "cam_far"), alarm(310, "cam_gate")])
    assert told(report) == [
        ("mission", "check_far", "aborted", 300.0),
        ("transit", "base", "success", 360.0),
        ("mission", "check_gate", "success", 420.0),
        ("mission", "check_far", "success", 460.0),
    ]
    far, gate = report.events
    assert (far.outcome, far.start_s, far.look_s, far.to_look_s, len(far.runs)) == ("answered", 300.0, 520.0, 220.0, 2)
    assert (gate.outcome, gate.received_s, gate.to_look_s) == ("answered", 360.0, 130.0)
    again = [e.data for e in shift_log(report) if e.kind == "mission.queued" and e.data.get("again")]
    assert [(d["mission"], d["events"]) for d in again] == [("check_far", ["e1"])]
    assert (report.interrupted, report.answered, report.to_look_median_s, report.to_look_max_s) == (1, 2, 175.0, 220.0)
    assert (report.failed, report.succeeded, report.ok) == (0, 2, True)


async def test_a_second_alarm_for_a_mission_still_waiting_is_answered_by_the_same_run(work):
    report = await alarms(work, alarm_site(work), [alarm(5, "cam_gate"), alarm(15, "cam_gate")])
    assert told(report)[:3] == [
        ("mission", "patrol", "aborted", 0.0),
        ("transit", "base", "success", 20.0),
        ("mission", "check_gate", "success", 40.0),
    ]
    first, second = report.events
    assert (first.merged, second.merged, report.merged) == (False, True, 1)
    assert (first.to_look_s, second.to_look_s) == (55.0, 45.0) and first.runs == second.runs
    assert report.episodes[2].events == ["e1", "e2"] and report.answered == 2


async def test_an_event_no_trigger_waits_for_is_recorded_and_changes_nothing(work):
    report = await alarms(work, alarm_site(work), [alarm(30, "cam_roof"), {"at": 40, "name": "door_open"}])
    assert told(report) == [("mission", "patrol", "success", 0.0), ("mission", "patrol", "success", 600.0)]
    assert [(e.outcome, e.mission, e.reason) for e in report.events] == [
        ("unmatched", None, "no trigger of the site waits for it")
    ] * 2
    assert (report.answered, report.to_look_p95_s, report.ok) == (0, None, True)
    assert [e.kind for e in shift_log(report)].count("event.unmatched") == 2


async def test_priority_means_the_same_for_a_mission_of_the_schedule(work):
    missions = {"patrol": {"plan": "walk", "priority": 1}, "rounds": {"plan": "round", "priority": 5}}
    triggers = [{"every": "10m", "mission": "patrol"}, {"every": "10m", "first": "30s", "mission": "rounds"}]
    report = await alarms(work, alarm_site(work, missions=missions, triggers=triggers), [], seconds=500)
    assert told(report) == [
        ("mission", "patrol", "aborted", 0.0),
        ("transit", "base", "success", 60.0),
        ("mission", "rounds", "success", 120.0),
    ]
    assert report.episodes[0].interrupted_by == "rounds" and (report.interrupted, report.not_started) == (1, 0)


async def test_nothing_is_interrupted_once_the_time_of_the_shift_is_over(work):
    """A running mission finishes and no new one starts: an alarm that would start nothing interrupts nothing."""
    report = await alarms(work, alarm_site(work), [alarm(40, "cam_gate")], seconds=50)
    assert told(report) == [("mission", "patrol", "success", 0.0), ("mission", "check_gate", "not_started", None)]
    (event,) = report.events
    assert (event.outcome, event.reason) == ("waiting", "its mission had not run to a look when the shift ended")
    assert (report.interrupted, report.not_started, report.ok) == (0, 1, False)


async def test_a_mission_the_robot_has_no_way_to_begin_is_refused_with_its_reason(work):
    """The fake walks through walls into a pocket. The alarm that arrives meanwhile has no way to where missions
    begin: it is refused at the door, and the robot is stranded as before."""
    walls = [
        {"x": 20, "y": 5.5, "w": 4, "d": 0.3, "h": 2},
        {"x": 18, "y": 7.5, "w": 0.3, "d": 3, "h": 2},
        {"x": 22, "y": 7.5, "w": 0.3, "d": 3, "h": 2},
        {"x": 20, "y": 9, "w": 4, "d": 0.3, "h": 2},
    ]
    places = {**SCENE["locations"], "pocket": {"pose": {"x": 20, "y": 7}}}
    (work / "scenes" / "site.yaml").write_text(yaml.safe_dump({**SCENE, "locations": places, "obstacles": walls}))
    intrude = {"id": "intrude", "steps": [{"skill": "navigate", "params": {"to": "pocket"}, "deadline_s": 200}]}
    (work / "plans" / "intrude.yaml").write_text(yaml.safe_dump(intrude))
    missions = {"in": {"plan": "intrude"}, "check_gate": {"plan": "look_gate", "priority": 5}}
    triggers = [{"every": "10m", "mission": "in"}, {"on": "alarm", "mission": "check_gate"}]
    report = await alarms(work, alarm_site(work, missions=missions, triggers=triggers), [alarm(10, "cam_gate")])
    assert report.status == "stranded" and (report.refused, report.started, report.ok) == (1, 1, False)
    refused = report.episodes[-1]
    assert (refused.mission, refused.status, refused.events) == ("check_gate", "refused", ["e1"])
    assert refused.reason.startswith("no way to 'base' from where the robot stands")
    assert (report.events[0].outcome, report.events[0].reason) == ("refused", refused.reason)
    assert "mission.refused" in [e.kind for e in shift_log(report)]


async def test_a_charge_a_mission_waits_for_gives_way_to_a_more_urgent_one(work):
    """The third `far_out` needs more charge and waits for it on the dock from 480 s. An alarm at 500 s cuts the
    wait: its mission needs less and runs at once. `far_out` then charges for what both took, and starts at 840 s;
    due again at 720 s while it waited, it is queued once."""
    missions = {"far_out": {"plan": "long"}, "check_gate": {"plan": "look_gate", "priority": 5}}
    triggers = [{"every": "4m", "mission": "far_out"}, {"on": "alarm", "mission": "check_gate"}]
    path = alarm_site(work, missions=missions, triggers=triggers)
    report = await alarms(work, path, [alarm(500, "cam_gate")], seconds=900)
    assert [(e.mission, e.due_s, e.start_s) for e in report.episodes] == [
        ("far_out", 0.0, 0.0),
        ("far_out", 240.0, 240.0),
        ("check_gate", 500.0, 500.0),
        ("far_out", 480.0, 840.0),
    ]
    assert report.events[0].to_look_s == 20.0 and (report.merged, report.interrupted, report.succeeded) == (1, 0, 4)
    assert report.battery_min_pct >= report.floor_pct
    waits = [e.data["sim_t"] for e in shift_log(report) if e.kind == "mission.waits_for_charge"]
    assert waits == [480.0, 540.0]


async def test_a_charge_cut_at_a_time_of_the_schedule_that_never_comes_still_ends(work):
    """The urgent round is first due at 510 s, after the shift's 500 s: it is never due. The charge `far_out` waits
    for is cut there all the same, and must not wait on for a time that will not come."""
    missions = {"far_out": {"plan": "long"}, "rounds": {"plan": "round", "priority": 5}}
    triggers = [{"every": "4m", "mission": "far_out"}, {"every": "1h", "first": 510, "mission": "rounds"}]
    path = alarm_site(work, missions=missions, triggers=triggers)
    report = await asyncio.wait_for(alarms(work, path, [], seconds=500), timeout=20)
    assert [(e.mission, e.status) for e in report.episodes] == [
        ("far_out", "success"),
        ("far_out", "success"),
        ("far_out", "not_started"),
    ]
    assert report.status == "completed" and report.ended_s == 510.0


async def test_drawn_alarms_make_the_same_shift_with_the_same_seed(work):
    path = alarm_site(work)
    draw = {
        "draw": [
            {
                "name": "alarm",
                "count": 6,
                "every": "10m",
                "between": [0, 115],
                "data": {"camera": ["cam_gate", "cam_far"]},
            }
        ]
    }

    async def run(seed: int):
        report = await run_shift(
            path, 3600, mode="fake", seed=seed, runs_dir=work / "runs", root=work, events=parse_timeline(draw)
        )
        return [(e.at_s, e.data["camera"], e.to_look_s) for e in report.events], told(report), report

    once, again, other = await run(1), await run(1), await run(2)
    assert once[:2] == again[:2] and once[0] != other[0]
    report = once[2]
    assert (len(report.events), report.answered, report.seed) == (6, 6, 1)
    assert {e.looked_at for e in report.events} == {"gate", "far"}
    assert all(e.looked_at == e.data["camera"].removeprefix("cam_") for e in report.events)  # the right place
    assert report.to_look_median_s <= report.to_look_p95_s <= report.to_look_max_s
    assert report.battery_min_pct >= report.floor_pct  # an alarm waits for the charge its mission needs, like any


async def test_a_file_that_is_not_a_timeline_is_refused_before_a_robot_is_opened(work):
    (work / "events").mkdir()
    (work / "events" / "bad.yaml").write_text("events: [{ at: soon, name: alarm }]\n")
    with pytest.raises(TimelineError, match=r"events\.0\.at: 'soon' is not a duration"):
        await run_shift(alarm_site(work), 60, mode="fake", runs_dir=work / "runs", root=work, events="bad")
    with pytest.raises(TimelineError, match="no timeline 'night'"):
        await run_shift(alarm_site(work), 60, mode="fake", runs_dir=work / "runs", root=work, events="night")
    assert not (work / "runs").exists()


CAMERA_PLACES = {"cam_pump": "pump_A", "cam_dock_b": "dock_B", "cam_door": "door_C"}
ALARM_CHECKS = {"check_pump", "check_dock_b", "check_door"}


def test_the_alarms_sample_can_run_and_a_charge_carries_a_patrol_and_a_check():
    check = check_site("yard_alarms")
    assert check.valid and check.start == "dock" and set(check.missions) == {"patrol", *ALARM_CHECKS}
    assert all(check.missions["patrol"].need_pct + check.missions[m].need_pct < 80 for m in ALARM_CHECKS)


async def test_twenty_alarms_during_the_patrols_of_the_yard_are_each_looked_at_in_their_place(tmp_path):
    """ADR-0035, on the samples: an alarm in each of the first twenty patrols, at a time and from a camera the seed
    draws. Every one interrupts its patrol and is looked at in its camera's place, within two minutes at the 95th
    percentile, and the robot gets home each time by legs that clear the yard's obstacles and go over no edge of its
    ground higher than the Go2's walking takes: from the loading dock by the foot of its ramp (ADR-0036)."""
    report = await run_shift("yard_alarms", 7 * 3600, mode="fake", runs_dir=tmp_path, events="yard_alarms")
    assert (report.status, report.failed, report.refused, report.not_started) == ("completed", 0, 0, 0)
    assert (len(report.events), report.answered, report.interrupted) == (20, 20, 20)
    assert all(e.looked_at == CAMERA_PLACES[e.data["camera"]] for e in report.events)
    assert all(e.interrupted_by in ALARM_CHECKS for e in report.episodes if e.reason == "preempted")
    assert report.to_look_median_s <= report.to_look_p95_s <= 120.0
    assert report.transits >= 15 and transit_legs_not_to_walk(report) == []
    assert report.battery_min_pct > report.floor_pct


# --- live: events a program posts while the shift runs (ADR-0040) ------------------------------------------------
# A shift that listens runs at the pace of the wall clock. The fake walks at once, so these last a moment of real
# time: what is checked is where an event enters the loop, not how long the robot takes.
ONLY_ALARMS = ALARM_TRIGGERS[1:]


async def live(work: Path, path: Path, feed: EventFeed, seconds: float = 5.0, on_event=None):
    return await run_shift(
        path, seconds, mode="fake", runs_dir=work / "runs", root=work, events=feed, on_event=on_event
    )  # fmt: skip


def ran(report) -> list[tuple]:
    return [(e.kind, e.mission, e.status) for e in report.episodes]


async def test_an_event_posted_to_a_standing_robot_ends_its_wait_and_becomes_a_mission(work, monkeypatch):
    monkeypatch.setattr("spingi.shift.LIVE_SLICE_S", 0.05)
    feed = EventFeed()
    posting = threading.Timer(0.2, feed.post, args=("alarm",), kwargs={"camera": "cam_gate"})  # another thread

    def seen(e):
        if e.kind == "shift.start":
            posting.start()  # counted from the shift's start, not the test's: a slow machine does not move it
        elif e.kind == "mission.end":
            feed.close()  # nothing more will come

    report = await live(work, alarm_site(work, triggers=ONLY_ALARMS), feed, on_event=seen)
    assert (report.live, report.status, report.ok) == (True, "completed", True)
    assert ran(report) == [("mission", "check_gate", "success")]
    (event,) = report.events
    assert (event.id, event.name, event.data) == ("e1", "alarm", {"camera": "cam_gate"})
    assert (event.mission, event.outcome, event.looked_at) == ("check_gate", "answered", "gate")
    assert 0.15 < event.at_s <= event.received_s < event.at_s + 1.0  # its time is when it was posted
    assert report.episodes[0].due_s == event.at_s and report.ended_s < 4.0  # the closed feed ended the shift
    assert feed.clock is None  # the shift is over: the feed no longer takes its time


async def test_an_event_posted_during_a_patrol_interrupts_it_between_two_steps(work, monkeypatch):
    feed, walk_to, posted = EventFeed(), FakeAdapter.walk_to, []

    async def walk_and_post(self, pose, max_speed):
        if not posted:
            posted.append(feed.post("alarm", camera="cam_gate"))  # while the patrol walks its first leg
        await walk_to(self, pose, max_speed)

    monkeypatch.setattr(FakeAdapter, "walk_to", walk_and_post)
    report = await live(
        work,
        alarm_site(work),
        feed,
        on_event=lambda e: feed.close() if e.kind == "mission.end" and e.data["mission"] == "check_gate" else None,
    )
    assert ran(report) == [
        ("mission", "patrol", "aborted"),
        ("transit", "base", "success"),
        ("mission", "check_gate", "success"),
    ]
    patrol = report.episodes[0]
    assert (patrol.reason, patrol.interrupted_by) == ("preempted", "check_gate")
    manifest = json.loads((Path(patrol.episode_dir) / "manifest.json").read_text())
    assert (manifest["steps_completed"], manifest["steps_total"]) == (1, 4)
    assert report.events[0].outcome == "answered" and (report.interrupted, report.failed) == (1, 0)
    queues = [e.data for e in shift_log(report) if e.kind == "shift.queue"]
    assert [(q["running"] and q["running"]["mission"], [w["mission"] for w in q["waiting"]]) for q in queues] == [
        (None, ["patrol"]),
        ("patrol", []),
        ("patrol", ["check_gate"]),
        (None, ["check_gate"]),
        ("base", ["check_gate"]),  # the transit back to where missions begin
        (None, ["check_gate"]),
        ("check_gate", []),
        (None, []),
    ]
    assert queues[2]["waiting"] == [
        {"mission": "check_gate", "priority": 5, "due_s": report.events[0].at_s, "cause": "event", "events": ["e1"]}
    ]
    assert queues[4]["running"] == {"episode": "transit", "mission": "base", "run": report.episodes[1].run_id}


async def test_a_line_that_is_not_an_event_and_an_event_no_trigger_waits_for_are_recorded(work, monkeypatch):
    now, reads = _Shift.now, itertools.count()
    # a clock that has moved at every reading, as a slow machine's does between two of them
    monkeypatch.setattr(_Shift, "now", lambda self: now(self) + next(reads) * 1e-3)
    feed = EventFeed()
    feed.read_lines(['{"name": "alarm", "data": {"camera": "cam_roof"}}\n', "open the gate\n"]).join(timeout=5)
    report = await live(work, alarm_site(work, triggers=ONLY_ALARMS), feed)
    assert (report.status, report.started, report.ok) == ("completed", 0, True)
    (event,) = report.events  # posted before the shift listened: it happened when the shift took it in
    assert (event.outcome, event.reason) == ("unmatched", "no trigger of the site waits for it")
    assert event.at_s == event.received_s < 1.0
    (invalid,) = [e.data for e in shift_log(report) if e.kind == "event.invalid"]
    assert invalid["line"] == "open the gate" and invalid["reason"].startswith("Expecting value")
    assert report.ended_s < 2.0  # the end of the lines closed the feed, and nothing else was to come


async def test_a_shift_that_listens_waits_to_the_end_of_its_time(work, monkeypatch):
    monkeypatch.setattr("spingi.shift.LIVE_SLICE_S", 0.05)
    report = await live(work, alarm_site(work, triggers=ONLY_ALARMS), EventFeed(), seconds=0.4)
    assert (report.status, report.started, report.events, report.ok) == ("completed", 0, [], True)
    assert 0.4 <= report.ended_s < 3.0 and report.live
    start = shift_log(report)[0]
    assert start.kind == "shift.start" and start.data["live"] is True


async def test_a_shift_on_a_timeline_tells_its_queue_too_and_is_not_live(work):
    report = await alarms(work, alarm_site(work), [alarm(30, "cam_gate")])
    queues = [e.data for e in shift_log(report) if e.kind == "shift.queue"]
    assert queues[0] == {
        "sim_t": 0.0,
        "running": None,
        "waiting": [{"mission": "patrol", "priority": 1, "due_s": 0.0, "cause": "schedule", "events": []}],
    }
    assert queues[-1]["running"] is None and queues[-1]["waiting"] == [] and report.live is False
