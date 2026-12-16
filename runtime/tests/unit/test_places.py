"""A way between the places of a scene: straight legs clear of obstacles and, for a robot, of the edges of the ground
its walking does not take, the shortest chain of them (ADR-0032, ADR-0036)."""

import pytest

from spingi.assets import bundled_scenes
from spingi.core.types import Pose2D
from spingi.places import at_location, clear, length, start_location, way
from spingi.robots import G1, GO2
from spingi.scenes import load_scene, parse_scene

PLACES = {
    "dock": {"pose": {"x": 0, "y": 0}},
    "corner": {"pose": {"x": 0, "y": 4}},
    "far_corner": {"pose": {"x": 6, "y": 4}},
    "shelf": {"pose": {"x": 6, "y": 0}},
}
WALL = [{"x": 3, "y": 0.5, "w": 0.3, "d": 4, "h": 2}]  # between the dock and the shelf, open at the top
FENCE = {"geofence": {"x_min": -2, "x_max": 10, "y_min": -3, "y_max": 7}}
LOADING_DOCK = {  # a ramp up to a raised area, 45 cm above the ground on its other sides
    "extent": {"x_min": -2, "x_max": 10, "y_min": -5, "y_max": 7},
    "ramps": [{"x": [3, 6], "y": [-1, 1], "from_m": 0.0, "to_m": 0.45, "along": "x"}],
    "raised": [{"x": [6, 9], "y": [-1, 1], "height_m": 0.45}],
}
BY_THE_RAMP = {
    "dock": {"pose": {"x": 0, "y": 0}},
    "top": {"pose": {"x": 7, "y": 0}},  # on the raised area
    "below": {"pose": {"x": 7, "y": -4}},  # on the ground beside it
}


def scene(obstacles=(), locations=PLACES, robot=None, terrain=None):
    raw = {"locations": locations, "obstacles": list(obstacles), "safety": FENCE}
    if robot is not None:
        raw["robot"] = robot
    if terrain is not None:
        raw["terrain"] = terrain
        raw["safety"] = {"geofence": terrain["extent"]}
    return parse_scene(raw)


def test_with_nothing_in_the_way_the_way_is_the_place_itself():
    assert way(scene(), Pose2D(x=0, y=0), "shelf") == ["shelf"]
    assert way(scene(), Pose2D(x=0.05, y=0), "dock") == []  # already there, within the location's tolerance


def test_a_wall_in_the_way_is_walked_around_by_the_shortest_chain_of_clear_legs():
    walled = scene(WALL)
    assert not clear(walled, walled.locations["dock"].pose, walled.locations["shelf"].pose)
    assert way(walled, Pose2D(x=0, y=0), "shelf") == ["corner", "far_corner", "shelf"]
    assert length(walled, Pose2D(x=0, y=0), ["corner", "far_corner", "shelf"]) == pytest.approx(14.0)


def test_a_robot_between_places_first_walks_to_one_it_can_reach_straight():
    walled = scene(WALL)
    stopped = Pose2D(x=2.0, y=-0.5)  # short of the wall, on the dock's side
    assert at_location(walled, stopped) is None
    assert way(walled, stopped, "shelf") == ["corner", "far_corner", "shelf"]  # the dock is not needed


def test_no_chain_of_clear_legs_is_no_way():
    closed = scene([*WALL, {"x": 3, "y": 5, "w": 0.3, "d": 5, "h": 2}])  # the gap at the top closed too
    assert way(closed, Pose2D(x=0, y=0), "shelf") is None
    with pytest.raises(KeyError, match="no location 'nowhere'"):
        way(closed, Pose2D(x=0, y=0), "nowhere")


def test_a_robot_leaves_a_raised_area_by_its_ramp_and_not_off_its_side():
    raised = scene(locations=BY_THE_RAMP, terrain=LOADING_DOCK)
    top, below = raised.locations["top"].pose, raised.locations["below"].pose
    assert clear(raised, top, below) and way(raised, top, "below") == ["below"]  # the ground is not judged
    assert not clear(raised, top, below, GO2.max_step_m)  # off the side, 45 cm down
    assert way(raised, top, "below", GO2.max_step_m) == ["dock", "below"]  # down the ramp and around
    assert way(raised, below, "top", G1.max_step_m) == ["dock", "top"]
    on_it = Pose2D(x=8.0, y=0.5)  # between places, on the raised area
    assert way(raised, on_it, "below", GO2.max_step_m) == ["dock", "below"]


def test_an_edge_one_robot_takes_is_no_way_for_another():
    curb = {**LOADING_DOCK, "ramps": [], "raised": [{"x": [6, 9], "y": [-1, 1], "height_m": 0.10}]}
    stepped = scene(locations=BY_THE_RAMP, terrain=curb)
    assert way(stepped, Pose2D(x=0, y=0), "top", GO2.max_step_m) == ["top"]
    assert way(stepped, Pose2D(x=0, y=0), "top", G1.max_step_m) is None


def test_in_the_yard_the_way_between_the_loading_dock_and_the_dock_is_by_the_foot_of_the_ramp():
    """The leg a shift walked before ADR-0036: straight home from the loading dock, off the side of its ramp."""
    yard = load_scene(bundled_scenes()["yard_outdoor"])
    loading, dock = yard.locations["dock_B"].pose, yard.locations["dock"].pose
    assert way(yard, loading, "dock") == ["dock"]
    assert way(yard, loading, "dock", GO2.max_step_m) == ["ramp_foot", "dock"]
    assert way(yard, dock, "dock_B", GO2.max_step_m) == ["ramp_foot", "dock_B"]
    assert all(way(yard, dock, place, GO2.max_step_m) is not None for place in yard.locations)
    assert way(yard, dock, "door_C", G1.max_step_m) is None  # the curb is higher than its walking takes


def test_the_start_is_the_location_the_robot_starts_at():
    assert start_location(scene()) == "dock"
    assert start_location(scene(robot={"pose": {"x": 6, "y": 0.1, "yaw": 0}})) == "shelf"
    assert start_location(scene(robot={"pose": {"x": 3, "y": 3, "yaw": 0}})) is None


@pytest.mark.parametrize("name", sorted(bundled_scenes()))
def test_every_sample_starts_at_a_location_and_reaches_every_place_from_it(name):
    sample = load_scene(bundled_scenes()[name])
    start = start_location(sample)
    assert start is not None
    blocked = {"lab_blocked": {"workstation_B"}}.get(name, set())  # the wall there is the point of the scene
    for place in sample.locations:
        assert (way(sample, sample.locations[start].pose, place) is None) == (place in blocked), place
