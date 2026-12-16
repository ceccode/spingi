"""The timeline of a simulated shift: events written with their time and events drawn from a seed (ADR-0035)."""

import pytest

from spingi.assets import bundled_timelines, resolve_timeline
from spingi.timeline import TimelineError, load_timeline, parse_timeline, timeline_errors, timeline_events

HOUR = 3600.0
PATROLS = {"name": "alarm", "count": 4, "every": "15m", "between": ["5s", "90s"], "data": {"camera": ["a", "b", "c"]}}


def test_written_events_come_in_order_of_time_with_an_id_each():
    timeline = parse_timeline(
        {
            "events": [
                {"at": "12.5m", "name": "alarm", "data": {"camera": "cam_pump", "zone": 2}},
                {"at": 40, "name": "door_open"},
            ]
        }
    )
    first, second = timeline_events(timeline, HOUR)
    assert (first.id, first.name, first.at_s, first.data) == ("e1", "door_open", 40.0, {})
    assert (second.id, second.name, second.at_s, second.data) == (
        "e2",
        "alarm",
        750.0,
        {"camera": "cam_pump", "zone": 2},
    )


def test_the_same_seed_draws_the_same_events_and_another_seed_others():
    timeline = parse_timeline({"draw": [PATROLS]})
    once, again, other = (timeline_events(timeline, HOUR, seed) for seed in (3, 3, 4))
    assert once == again and [e.at_s for e in once] != [e.at_s for e in other]
    assert [e.id for e in once] == ["e1", "e2", "e3", "e4"]


def test_with_every_one_event_falls_in_the_window_of_each_period():
    timeline = parse_timeline({"draw": [{**PATROLS, "count": 20}]})
    events = timeline_events(timeline, 6 * HOUR, seed=1)
    assert len(events) == 20
    for k, event in enumerate(events):
        assert 5.0 <= event.at_s - k * 900.0 <= 90.0
        assert event.name == "alarm" and event.data["camera"] in ("a", "b", "c")
    assert {e.data["camera"] for e in events} == {"a", "b", "c"}  # a list is a choice, drawn for each event


def test_without_every_the_events_are_spread_over_the_window_or_the_whole_shift():
    spread = timeline_events(parse_timeline({"draw": [{"name": "alarm", "count": 50}]}), HOUR, seed=2)
    assert len(spread) == 50 and 0.0 <= spread[0].at_s < spread[-1].at_s < HOUR
    assert spread[-1].at_s - spread[0].at_s > HOUR / 2
    window = {"name": "alarm", "count": 50, "between": ["10m", "20m"], "data": {"camera": "cam_door"}}
    assert all(600.0 <= e.at_s <= 1200.0 for e in timeline_events(parse_timeline({"draw": [window]}), HOUR, seed=2))


def test_an_event_at_or_after_the_end_of_the_shift_is_left_out():
    timeline = parse_timeline(
        {"events": [{"at": "30m", "name": "alarm"}, {"at": "1h", "name": "alarm"}], "draw": [PATROLS]}
    )
    events = timeline_events(timeline, HOUR)
    assert len(events) == 5 and all(e.at_s < HOUR for e in events)  # the fourth period starts at 45 minutes
    assert len(timeline_events(timeline, 1000.0)) == 2  # 900 s plus a window that ends at 990 s


def test_two_draws_do_not_share_their_numbers():
    one = timeline_events(parse_timeline({"draw": [PATROLS]}), HOUR, seed=5)
    two = timeline_events(parse_timeline({"draw": [PATROLS, PATROLS]}), HOUR, seed=5)
    assert len(two) == 8 and len({e.at_s for e in two}) == 8 and {e.at_s for e in one} < {e.at_s for e in two}


@pytest.mark.parametrize(
    ("raw", "line"),
    [
        ({"event": []}, "event: Extra inputs are not permitted"),
        ({"events": [{"at": "soon", "name": "alarm"}]}, "events.0.at: 'soon' is not a duration"),
        ({"events": [{"at": 5, "name": "fire alarm"}]}, "events.0.name: String should match pattern"),
        (
            {"events": [{"at": 5, "name": "alarm", "data": {"camera": ["a"]}}]},
            "events.0.data.camera: a value of an event",
        ),
        ({"events": [{"at": 5, "name": "alarm", "when": 3}]}, "events.0.when: Extra inputs are not permitted"),
        ({"draw": [{"name": "alarm", "count": 0}]}, "draw.0.count: Input should be greater than or equal to 1"),
        ({"draw": [{"name": "alarm", "count": 2, "between": ["90s", "5s"]}]}, "draw.0: between: two times, the first"),
        ({"draw": [{"name": "alarm", "count": 2, "between": ["5s"]}]}, "draw.0.between: List should have at least 2"),
        ({"draw": [{**PATROLS, "between": ["5s", "20m"]}]}, "draw.0: between: with every, a window inside the period"),
        ({"draw": [{**PATROLS, "data": {"camera": []}}]}, "draw.0: data.camera: a choice needs at least one value"),
        ({"draw": [{**PATROLS, "every": 0}]}, "draw.0.every: Input should be greater than 0"),
    ],
)
def test_every_mistake_is_named_in_one_line(raw, line):
    errors = timeline_errors(raw)
    assert any(e.startswith(line) for e in errors), errors


def test_a_file_that_is_not_a_timeline_says_so(tmp_path):
    assert timeline_errors(["alarm"]) == ["a timeline is a mapping with events and draw"]
    with pytest.raises(TimelineError) as caught:
        parse_timeline({"events": [{"at": -1, "name": "alarm"}], "drawn": []}, "night.yaml")
    assert str(caught.value).startswith("invalid timeline (night.yaml): ") and len(caught.value.errors) == 2
    broken = tmp_path / "broken.yaml"
    broken.write_text("events: [at\n")
    with pytest.raises(TimelineError, match="not valid YAML"):
        load_timeline(broken)


def test_a_timeline_is_read_from_a_file_and_an_empty_one_has_no_events(tmp_path):
    path = tmp_path / "night.yaml"
    path.write_text("events:\n  - { at: 2m, name: alarm, data: { camera: cam_gate } }\n")
    (event,) = timeline_events(load_timeline(path), HOUR)
    assert (event.at_s, event.data) == (120.0, {"camera": "cam_gate"})
    assert timeline_events(parse_timeline({}), HOUR) == []


def test_the_sample_draws_one_alarm_in_each_of_the_first_twenty_patrols():
    assert set(bundled_timelines()) == {"yard_alarms"}
    events = timeline_events(load_timeline(resolve_timeline("yard_alarms")), 7 * HOUR, seed=0)
    assert len(events) == 20 and {e.name for e in events} == {"alarm"}
    assert all(5.0 <= e.at_s - 1200.0 * n <= 85.0 for n, e in enumerate(events))
    assert {e.data["camera"] for e in events} == {"cam_pump", "cam_dock_b", "cam_door"}
