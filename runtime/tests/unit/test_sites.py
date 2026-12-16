"""The site file: one strict schema, like a scene's; every mistake named in one line (ADR-0032)."""

import json
from pathlib import Path

import pytest

from spingi.assets import bundled_sites, resolve_site
from spingi.sites import SiteError, json_schema, load_site, parse_site, seconds, site_errors

SITE = {
    "scene": "yard_outdoor",
    "robot": "go2",
    "missions": {"patrol": {"plan": "yard_patrol", "priority": 1}},
    "triggers": [{"every": "15m", "mission": "patrol"}],
}


def test_a_site_names_a_scene_a_robot_its_missions_and_when_they_are_due():
    site = parse_site(SITE)
    assert (site.scene, site.robot, site.dock, site.battery.floor_pct) == ("yard_outdoor", "go2", None, 20.0)
    (trigger,) = site.triggers
    assert (trigger.every, trigger.first, trigger.mission) == (900.0, 0.0, "patrol")


@pytest.mark.parametrize(
    ("value", "expected"),
    [("90s", 90.0), ("15m", 900.0), ("8h", 28800.0), ("1.5h", 5400.0), (600, 600.0), ("3600", 3600.0)],
)
def test_a_duration_is_seconds_or_a_number_with_its_unit(value, expected):
    assert seconds(value) == expected


@pytest.mark.parametrize("value", ["15 minutes", "m15", "", True, None, "-5m"])
def test_what_is_not_a_duration_is_refused(value):
    with pytest.raises(ValueError, match="duration"):
        seconds(value)


@pytest.mark.parametrize(
    ("change", "line"),
    [
        ({"triggers": [{"evry": "15m", "mission": "patrol"}]}, "triggers.0.evry: Extra inputs are not permitted"),
        ({"triggers": [{"every": "15m", "mission": "guard"}]}, "triggers.0.mission: no mission 'guard' in missions"),
        ({"triggers": [{"every": 0, "mission": "patrol"}]}, "triggers.0.every: Input should be greater than 0"),
        ({"triggers": [{"every": "soon", "mission": "patrol"}]}, "triggers.0.every: 'soon' is not a duration"),
        ({"robot": "spot"}, "robot: unknown robot 'spot' (known: g1, go2)"),
        ({"missions": {}}, "missions: Dictionary should have at least 1 item"),
        ({"missions": {"patrol": {"plan": "yard_patrol", "priority": 101}}}, "missions.patrol.priority: Input should"),
        ({"missions": {"night patrol": {"plan": "yard_patrol"}}}, "missions.night patrol: String should match"),
        ({"battery": {"floor_pct": 5}}, "battery.floor_pct: Input should be greater than or equal to 10"),
        ({"dock": "the dock"}, "dock: String should match pattern"),
        ({"schedule": []}, "schedule: Extra inputs are not permitted"),
        ({"triggers": [{"mission": "patrol"}]}, "triggers.0: a trigger has every (a schedule) or on (an event)"),
        ({"triggers": [{"every": "15m", "on": "alarm", "mission": "patrol"}]}, "triggers.0: a trigger has every"),
        ({"triggers": [{"on": "alarm", "first": "1m", "mission": "patrol"}]}, "triggers.0: first goes with every"),
        ({"triggers": [{"every": "1m", "where": {"camera": "c"}, "mission": "patrol"}]}, "triggers.0: where goes"),
        ({"triggers": [{"on": "fire alarm", "mission": "patrol"}]}, "triggers.0.on: String should match pattern"),
        ({"triggers": [{"on": "alarm", "were": {}, "mission": "patrol"}]}, "triggers.0.were: Extra inputs"),
        (
            {"triggers": [{"on": "alarm", "where": {"camera": ["cam_east"]}, "mission": "patrol"}]},
            "triggers.0.where.camera: a value of an event is text of at most 200 characters, a number, true or false",
        ),
    ],
)
def test_every_mistake_is_named_in_one_line(change, line):
    errors = site_errors({**SITE, **change})
    assert any(e.startswith(line) or line in e for e in errors), errors


def test_an_event_is_a_trigger_too_and_says_which_events_it_waits_for():
    """ADR-0035: `on` names the event, `where` what its data must hold. A site may have no schedule at all."""
    raw = {**SITE, "triggers": [{"on": "alarm", "where": {"camera": "cam_east", "zone": 2}, "mission": "patrol"}]}
    (trigger,) = parse_site(raw).triggers
    assert (trigger.on, trigger.where, trigger.every) == ("alarm", {"camera": "cam_east", "zone": 2}, None)
    assert trigger.matches("alarm", {"camera": "cam_east", "zone": 2, "confidence": 0.9})  # more data is fine
    assert not trigger.matches("alarm", {"camera": "cam_east"})  # a key of `where` is missing
    assert not trigger.matches("alarm", {"camera": "cam_west", "zone": 2})
    assert not trigger.matches("alarm", {"camera": "cam_east", "zone": True})  # true is not 2, nor 1
    assert not trigger.matches("door_open", {"camera": "cam_east", "zone": 2})
    (any_alarm,) = parse_site({**SITE, "triggers": [{"on": "alarm", "mission": "patrol"}]}).triggers
    assert any_alarm.matches("alarm", {}) and any_alarm.matches("alarm", {"camera": "cam_west"})
    (schedule,) = parse_site(SITE).triggers
    assert not schedule.matches("alarm", {})


def test_a_bare_on_in_yaml_is_the_key_and_not_the_boolean_it_reads_as(tmp_path):
    """YAML 1.1 reads `on` as true, so `{ on: alarm }` arrives with the key `True`: a site file is still written
    without quotes."""
    path = tmp_path / "site.yaml"
    path.write_text(
        "scene: yard_outdoor\nmissions: { check: { plan: yard_patrol } }\n"
        "triggers:\n  - { on: alarm, where: { camera: cam_east }, mission: check }\n"
        '  - { "on": door_open, mission: check }\n'
    )
    alarm, door = load_site(path).triggers
    assert (alarm.on, alarm.where, door.on) == ("alarm", {"camera": "cam_east"}, "door_open")
    path.write_text(
        "scene: yard_outdoor\nmissions: { check: { plan: yard_patrol } }\ntriggers: [{ on: yes, mission: check }]\n"
    )
    with pytest.raises(SiteError, match=r"triggers\.0\.on: Input should be a valid string"):
        load_site(path)  # an event cannot be called yes, no, on or off: YAML reads those as true and false


def test_the_published_schema_says_a_trigger_is_a_schedule_or_an_event():
    """docs/schemas/site.schema.json is generated from the model: regenerate it with `make schemas`."""
    published = Path(__file__).resolve().parents[3] / "docs" / "schemas" / "site.schema.json"
    assert json.loads(published.read_text(encoding="utf-8")) == json_schema(), "out of date: run `make schemas`"
    trigger = json_schema()["$defs"]["SiteTrigger"]
    assert trigger["oneOf"] == [{"required": ["every"]}, {"required": ["on"]}] and trigger["required"] == ["mission"]
    assert set(trigger["properties"]) == {"mission", "every", "first", "on", "where"}


def test_all_the_mistakes_at_once_and_a_file_that_is_not_a_site():
    with pytest.raises(SiteError) as caught:
        parse_site({**SITE, "robot": "spot", "dock": 3}, "my_site.yaml")
    assert str(caught.value).startswith("invalid site (my_site.yaml): ") and len(caught.value.errors) == 2
    assert site_errors(["scene"]) == ["a site is a mapping with scene, robot, dock, missions and triggers"]
    assert site_errors(None) == ["a site is a mapping with scene, robot, dock, missions and triggers"]


def test_a_yaml_mistake_is_a_site_error(tmp_path):
    broken = tmp_path / "broken.yaml"
    broken.write_text("scene: [yard\n")
    with pytest.raises(SiteError, match="not valid YAML"):
        load_site(broken)


def test_the_sample_is_a_site_and_is_found_by_name():
    assert set(bundled_sites()) == {"yard_alarms", "yard_shift"}
    site = load_site(resolve_site("yard_shift"))
    assert (site.scene, site.robot, site.dock) == ("yard_outdoor", "go2", "dock")


def test_the_alarms_sample_has_a_check_for_every_camera_more_urgent_than_the_patrol():
    site = load_site(resolve_site("yard_alarms"))
    checks = {t.where["camera"]: t.mission for t in site.triggers if t.on == "alarm"}
    assert checks == {"cam_pump": "check_pump", "cam_dock_b": "check_dock_b", "cam_door": "check_door"}
    assert all(site.missions[m].priority > site.missions["patrol"].priority for m in checks.values())


def test_the_schema_is_published_and_takes_durations_as_text_or_seconds():
    schema = json_schema()
    assert schema["title"] == "Spingi site" and set(schema["required"]) == {"scene", "missions", "triggers"}
    every = schema["$defs"]["SiteTrigger"]["properties"]["every"]
    assert {"type": "number", "minimum": 0} in every["anyOf"] and any("pattern" in s for s in every["anyOf"])
    json.dumps(schema)
