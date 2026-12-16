"""Geometry checks on a scene and on a plan in it: one scene built for each warning (ADR-0028)."""

import math

import pytest

from spingi.assets import bundled_plans, bundled_scenes
from spingi.core.plan import TaskPlan, load_plan
from spingi.robots import G1, GO2
from spingi.scene_check import (
    CLEARANCE_M,
    built_height,
    check_plan,
    check_scene,
    first_step_on,
    segment_hits_box,
    walking_length,
)
from spingi.scenes import SceneFile, load_scene, parse_scene


def scene(**sections) -> SceneFile:
    base = {
        "locations": {
            "dock": {"pose": {"x": 0, "y": 0, "yaw": 0}},
            "shelf": {"pose": {"x": 4, "y": 0, "yaw": 0}},
        },
        "safety": {"geofence": {"x_min": -2, "x_max": 10, "y_min": -5, "y_max": 5}},
    }
    return parse_scene({**base, **sections})


def plan(*steps: dict) -> TaskPlan:
    return TaskPlan.model_validate({"id": "p", "steps": list(steps)})


def codes(warnings) -> list[str]:
    return [w.code for w in warnings]


def test_a_scene_with_room_around_everything_has_no_warnings():
    assert check_scene(scene()) == []


# --- the fence ---------------------------------------------------------------------------------------------------
def test_a_location_outside_the_fence_is_an_emergency_stop_waiting():
    outside = scene(locations={"dock": {"pose": {"x": 0, "y": 0}}, "yard": {"pose": {"x": 12, "y": 0}}})
    (warning,) = check_scene(outside)
    assert warning.code == "outside_geofence" and warning.where == [(12.0, 0.0)]
    assert warning.message == "location 'yard' is outside the geofence: reaching it is an emergency stop"


def test_a_plain_stop_fence_says_stop():
    fence = {"geofence": {"x_min": -2, "x_max": 10, "y_min": -5, "y_max": 5}, "estop_on_geofence": False}
    outside = scene(locations={"yard": {"pose": {"x": 12, "y": 0}}}, safety=fence)
    assert check_scene(outside)[0].message.endswith("reaching it is a stop")


def test_a_place_at_the_edge_of_the_fence_is_one_overshoot_from_leaving_it():
    edge = scene(robot={"pose": {"x": -1.9, "y": 0}})
    (warning,) = check_scene(edge)
    assert warning.code == "near_geofence"
    assert warning.message.startswith("the robot's start is 0.10 m from the edge of the geofence")


def test_without_a_fence_nothing_is_outside():
    assert check_scene(scene(locations={"far": {"pose": {"x": 500, "y": 0}}}, safety={})) == []


# --- obstacles ---------------------------------------------------------------------------------------------------
def test_a_location_inside_a_box_or_touching_it():
    inside = scene(obstacles=[{"x": 4, "y": 0, "w": 1, "d": 1}])
    assert [w.message for w in check_scene(inside)] == ["location 'shelf' is inside obstacle 0 (a 1 x 1 m box at 4, 0)"]
    touching = scene(obstacles=[{"x": 4.6, "y": 0, "w": 1, "d": 1}])
    (warning,) = check_scene(touching)
    assert warning.code == "near_obstacle" and "is 0.10 m from obstacle 0" in warning.message


def test_a_stop_in_front_of_a_shelf_is_not_a_problem():
    """Stops stand 0.3 m from tables and racks on purpose: only a robot's body inside the box is a mistake."""
    assert check_scene(scene(obstacles=[{"x": 4.8, "y": 0, "w": 1, "d": 2}])) == []


def test_a_route_whose_leg_crosses_a_box_needs_a_waypoint():
    wall = [{"x": 2, "y": 0, "w": 0.3, "d": 4}]
    blocked = scene(obstacles=wall, routes={"dock->shelf": []})
    (warning,) = check_scene(blocked)
    assert warning.code == "leg_crosses_obstacle" and warning.where == [(0.0, 0.0), (4.0, 0.0)]
    assert warning.message == (
        "route dock->shelf: the leg from dock to shelf crosses obstacle 0 (a 0.3 x 4 m box at 2, 0): add a waypoint"
    )
    around = {
        "dock": {"pose": {"x": 0, "y": 0}},
        "past_the_wall": {"pose": {"x": 2, "y": 3}},
        "shelf": {"pose": {"x": 4, "y": 0}},
    }
    assert check_scene(scene(locations=around, obstacles=wall, routes={"dock->shelf": ["past_the_wall"]})) == []


def test_a_leg_that_brushes_a_box_is_a_crossing_for_a_robot_with_a_body():
    """The line misses the box by less than the robot's half width."""
    box = [{"x": 2, "y": 0.5 + CLEARANCE_M - 0.05, "w": 1, "d": 1}]
    assert codes(check_scene(scene(obstacles=box, routes={"dock->shelf": []}))) == ["leg_crosses_obstacle"]
    clear = [{"x": 2, "y": 0.5 + CLEARANCE_M + 0.05, "w": 1, "d": 1}]
    assert check_scene(scene(obstacles=clear, routes={"dock->shelf": []})) == []


@pytest.mark.parametrize(
    ("p", "q", "hits"),
    [
        ((0, 0), (4, 0), True),  # straight through
        ((0, 0), (1, 0), False),  # stops short
        ((0, 2), (4, 2), False),  # passes beside
        ((2, -3), (2, 3), True),  # along the other axis
        ((0, -1.01), (4, -1.01), False),  # parallel, just outside
        ((0, 3), (4, -3), True),  # diagonal through
        ((0, 3), (1.4, 1.1), False),  # diagonal that ends before it
        ((2, 0), (2, 0), True),  # a point inside
        ((9, 9), (9, 9), False),  # a point outside
    ],
)
def test_segment_against_a_box(p, q, hits):
    assert segment_hits_box(p, q, (1.5, -1.0, 2.5, 1.0)) is hits


# --- what the camera sees ----------------------------------------------------------------------------------------
def test_an_object_nobody_looks_at_says_who_is_nearest_and_why_not():
    behind = scene(objects={"gauge": {"cls": "gauge", "pose": {"x": 4, "y": 2, "z": 0.5}}})
    (warning,) = check_scene(behind)
    assert warning.code == "object_out_of_view" and warning.where == [(4.0, 2.0)]
    assert warning.message == (
        "object 'gauge' is in view from no location: the nearest, 'shelf', is 2.0 m away but outside the 40° either "
        f"side of the heading: yaw {math.pi / 2:.2f} would face it"
    )
    far = scene(objects={"gauge": {"cls": "gauge", "pose": {"x": 8, "y": 0, "z": 0.5}}})
    assert check_scene(far)[0].message.endswith("is 4.0 m away, and the camera reads up to 3 m")


def test_an_object_inside_a_box_is_hidden_from_a_camera():
    """Nothing collides with an object, so a scene can bury one in a shelf; the scene's truth would still find it."""
    shelf = [{"x": 5, "y": 0, "w": 0.6, "d": 2, "h": 1.8}]
    buried = scene(obstacles=shelf, objects={"box": {"cls": "box", "pose": {"x": 4.9, "y": 0, "z": 1.0}}})
    (warning,) = check_scene(buried)
    assert warning.code == "object_inside_obstacle" and warning.where == [(4.9, 0.0)]
    assert warning.message == (
        "object 'box' is inside obstacle 0 (a 0.6 x 2 m box at 5, 0), which is 1.8 m high: a camera sees the box, "
        "not the object. Put it on top (z above 1.8) or in front of it"
    )
    on_top = scene(obstacles=shelf, objects={"box": {"cls": "box", "pose": {"x": 4.9, "y": 0, "z": 1.85}}})
    in_front = scene(obstacles=shelf, objects={"box": {"cls": "box", "pose": {"x": 4.6, "y": 0, "z": 1.0}}})
    assert check_scene(on_top) == [] and check_scene(in_front) == []


def test_an_object_in_front_of_a_stop_or_without_a_known_position_is_fine():
    seen = scene(objects={"box": {"cls": "box", "pose": {"x": 5, "y": 0.5, "z": 1}}, "lost": {"cls": "key"}})
    assert check_scene(seen) == []


def test_a_stop_that_looks_at_something_wants_a_landmark_when_the_scene_has_them():
    box = {"box": {"cls": "box", "pose": {"x": 5, "y": 0, "z": 1}}}
    behind = [{"marker_id": 1, "x": 2, "y": 0, "facing": 0.0, "size_m": 0.3}]  # behind the robot at the shelf
    (warning,) = check_scene(scene(objects=box, landmarks=behind))
    assert warning.code == "stop_without_landmark" and warning.message.startswith("location 'shelf' looks at")
    ahead = [{"marker_id": 1, "x": 6.5, "y": 1, "facing": 3.14, "size_m": 0.3}]
    assert check_scene(scene(objects=box, landmarks=ahead)) == []
    too_far_for_its_size = [{"marker_id": 1, "x": 6.5, "y": 1, "facing": 3.14, "size_m": 0.2}]
    assert codes(check_scene(scene(objects=box, landmarks=too_far_for_its_size))) == ["stop_without_landmark"]
    assert check_scene(scene(objects=box)) == []  # no landmarks: the scene is not meant for drifting odometry


# --- a plan in its scene -----------------------------------------------------------------------------------------
WALL = [{"x": 2, "y": 0, "w": 0.3, "d": 4}]
AROUND = {
    "dock": {"pose": {"x": 0, "y": 0}},
    "past_the_wall": {"pose": {"x": 2, "y": 3}},
    "shelf": {"pose": {"x": 4, "y": 0}},
}


def test_a_navigate_through_a_wall_is_said_before_a_run_is_spent_on_it():
    walled = scene(locations=AROUND, obstacles=WALL)
    (warning,) = check_plan(plan({"skill": "navigate", "params": {"to": "shelf"}}), walled)
    assert warning.code == "leg_crosses_obstacle" and warning.where == [(0.0, 0.0), (4.0, 0.0)]
    assert warning.message == (
        "step 0 (navigate): the leg from the start to shelf crosses obstacle 0 (a 0.3 x 4 m box at 2, 0): "
        "add a waypoint with via"
    )
    with_via = plan({"skill": "navigate", "params": {"to": "shelf", "via": ["past_the_wall"]}})
    assert check_plan(with_via, walled) == []


def test_the_robot_is_followed_from_leg_to_leg():
    walled = scene(locations=AROUND, obstacles=WALL)
    there_and_back = plan(
        {"skill": "navigate", "params": {"to": "shelf", "via": ["past_the_wall"]}},
        {"skill": "say", "params": {"text": "here"}},
        {"skill": "navigate", "params": {"to": "dock"}},
    )
    (warning,) = check_plan(there_and_back, walled)
    assert warning.message.startswith("step 2 (navigate): the leg from shelf to dock crosses obstacle 0")


def test_an_inspection_from_where_nothing_is_in_view():
    gauge = {"gauge_01": {"cls": "gauge", "marker_id": 1, "pose": {"x": 4, "y": 2, "z": 0.5}}}
    looking_away = scene(objects=gauge)
    inspect = plan({"skill": "inspect", "params": {"target": "shelf", "checks": ["present:gauge", "absent:leak"]}})
    (warning,) = check_plan(inspect, looking_away)
    assert warning.code == "nothing_in_view" and warning.where == [(4.0, 0.0), (4.0, 2.0)]
    assert warning.message == (
        "step 0 (inspect): from 'shelf' nothing of class 'gauge' is in view: 'gauge_01' is 2.0 m away but outside "
        "the 40° either side of the heading: yaw 1.57 would face it"
    )
    facing = {**AROUND, "shelf": {"pose": {"x": 4, "y": 0, "yaw": 1.57}}}
    assert check_plan(inspect, scene(locations=facing, objects=gauge)) == []
    missing = plan({"skill": "inspect", "params": {"target": "shelf", "checks": ["present:valve"]}})
    assert check_plan(missing, looking_away)[0].message.endswith("the scene has no 'valve' with a known position")


def test_a_detect_looks_from_where_the_robot_stands():
    box = {"box_1": {"cls": "box", "marker_id": 2, "pose": {"x": 5, "y": 0, "z": 1}}}
    world = scene(objects=box)
    from_the_start = plan({"skill": "detect", "params": {"cls": "box"}})
    assert check_plan(from_the_start, world)[0].message.startswith(
        "step 0 (detect): from the start nothing of class 'box' is in view: 'box_1' is 5.0 m away"
    )
    at_the_shelf = plan({"skill": "navigate", "params": {"to": "shelf"}}, {"skill": "detect", "params": {"cls": "box"}})
    assert check_plan(at_the_shelf, world) == []


def test_what_is_only_known_at_run_time_is_left_to_the_run():
    """A reference to an earlier step's evidence, or a name the scene lacks (validate_plan's to refuse)."""
    world = scene(obstacles=WALL)
    unknown = plan(
        {"skill": "detect", "params": {"cls": "box"}},
        {"skill": "navigate", "params": {"to": "$detect.objects[0].id"}},
        {"skill": "navigate", "params": {"to": "nowhere"}},
        {"skill": "inspect", "params": {"target": "nowhere", "checks": ["present:box"]}},
    )
    assert codes(check_plan(unknown, world)) == ["nothing_in_view"]  # only the detect, from the start


# --- what a gliding base hides -----------------------------------------------------------------------------------
FAR = {"dock": {"pose": {"x": 0, "y": 0}}, "bend": {"pose": {"x": 4, "y": 3}}, "shelf": {"pose": {"x": 8, "y": 0}}}


def test_a_long_walk_needs_more_than_the_minute_a_navigate_has():
    slow = {"skill": "navigate", "params": {"to": "shelf", "max_speed": 0.2}}
    (warning,) = check_plan(plan(slow), scene(locations=FAR))
    assert warning.code == "tight_deadline" and warning.where == [(0.0, 0.0), (8.0, 0.0)]
    assert warning.message == (
        "step 0 (navigate): 8.0 m at 0.2 m/s take 40 s for a base that glides and up to 80 s for a robot that walks "
        "(--physics, --realistic); the step has 60 s, navigate's default: give the step a longer deadline_s, or split "
        "it in two"
    )
    assert check_plan(plan({**slow, "deadline_s": 80}), scene(locations=FAR)) == []
    (short,) = check_plan(plan({**slow, "deadline_s": 50}), scene(locations=FAR))
    assert "; the step has 50 s: give the step" in short.message
    assert check_plan(plan({"skill": "navigate", "params": {"to": "shelf"}}), scene(locations=FAR)) == []  # 0.5 m/s


def test_the_time_of_a_walk_counts_every_leg_and_the_scenes_speed_cap():
    fence = {"x_min": -2, "x_max": 10, "y_min": -5, "y_max": 5}
    capped = scene(locations=FAR, safety={"geofence": fence, "max_speed": 0.3})
    around = plan({"skill": "navigate", "params": {"to": "shelf", "via": ["bend"], "max_speed": 1.0}})
    (warning,) = check_plan(around, capped)
    assert warning.message.startswith(
        "step 0 (navigate): 10.0 m at 0.3 m/s take 33 s for a base that glides and up to 67"
    )
    assert warning.where == [(0.0, 0.0), (8.0, 0.0)]
    assert check_plan(around, scene(locations=FAR)) == []  # at the 1.0 m/s the step asks for


def test_a_plan_whose_budget_only_a_gliding_base_keeps():
    steps = [{"skill": "navigate", "params": {"to": "shelf"}}, {"skill": "navigate", "params": {"to": "dock"}}]
    there_and_back = TaskPlan.model_validate({"id": "p", "deadline_s": 30, "steps": steps})
    (warning,) = check_plan(there_and_back, scene())
    assert warning.code == "tight_deadline" and warning.where == []
    assert warning.message == (
        "the plan walks 8.0 m: 16 s for a base that glides and up to 32 s for a robot that walks (--physics, "
        "--realistic), before anything else it does; its deadline_s is 30 s: a run that walks may end as DEADLINE. "
        "Raise it"
    )
    assert check_plan(there_and_back.model_copy(update={"deadline_s": 32}), scene()) == []
    assert check_plan(there_and_back.model_copy(update={"deadline_s": None}), scene()) == []


def test_the_walking_length_of_a_plan_follows_its_legs_from_the_start():
    """What a shift plans its battery with (ADR-0032)."""
    around = plan(
        {"skill": "navigate", "params": {"to": "shelf", "via": ["bend"]}},
        {"skill": "say", "params": {"text": "here"}},
        {"skill": "navigate", "params": {"to": "dock"}},
        {"skill": "navigate", "params": {"to": "$detect.objects[0].id"}},  # known at run time: not counted
    )
    assert walking_length(around, scene(locations=FAR)) == pytest.approx(5 + 5 + 8)
    assert walking_length(plan({"skill": "say", "params": {"text": "hi"}}), scene()) == 0.0


def test_an_object_without_a_tag_is_invisible_to_a_camera_that_reads_tags():
    parcel = {"parcel_1": {"cls": "parcel", "pose": {"x": 5, "y": 0, "z": 0.2}}}
    look = plan({"skill": "inspect", "params": {"target": "shelf", "checks": ["absent:parcel", "present:parcel"]}})
    (warning,) = check_plan(look, scene(objects=parcel))  # said once for the class, however many checks name it
    assert warning.code == "object_without_marker" and warning.where == [(5.0, 0.0)]
    assert warning.message == (
        "step 0 (inspect): 'parcel_1' of class 'parcel' has no marker_id: a camera that reads tags (--perception "
        "markers, --realistic) does not recognise it, so the step sees no 'parcel' whatever is there. Give the "
        "object a marker_id"
    )
    tagged = {"parcel_1": {**parcel["parcel_1"], "marker_id": 4}}
    assert check_plan(look, scene(objects=tagged)) == []
    detect = plan({"skill": "navigate", "params": {"to": "shelf"}}, {"skill": "detect", "params": {"cls": "parcel"}})
    assert codes(check_plan(detect, scene(objects=parcel))) == ["object_without_marker"]
    two = {**tagged, "parcel_2": {"cls": "parcel", "pose": {"x": 5, "y": 0.5, "z": 0.2}}, "parcel_3": {"cls": "parcel"}}
    (both,) = check_plan(look, scene(objects=two))  # the tagged one is fine; one of the others has no known place
    assert "'parcel_2', 'parcel_3' of class 'parcel' have no marker_id" in both.message
    assert "does not recognise them" in both.message and both.where == [(5.0, 0.5)]
    other_class = plan({"skill": "inspect", "params": {"target": "shelf", "checks": ["absent:leak", "door closed"]}})
    assert check_plan(other_class, scene(objects=parcel)) == []


# --- the ground --------------------------------------------------------------------------------------------------
# A loading dock 45 cm high, reached from the west by a ramp 2 m wide, and a 10 cm curb to the north.
GROUND = {
    "extent": {"x_min": -3, "x_max": 11, "y_min": -6, "y_max": 6},
    "ramps": [{"x": [3, 6], "y": [-1, 1], "from_m": 0.0, "to_m": 0.45, "along": "x"}],
    "raised": [{"x": [6, 9], "y": [-1, 1], "height_m": 0.45}, {"x": [-2, 2], "y": [3, 5], "height_m": 0.10}],
}
ON_THE_GROUND = {
    "dock": {"pose": {"x": 0, "y": 0}},
    "top": {"pose": {"x": 7, "y": 0}},
    "beside": {"pose": {"x": 4.5, "y": -3}},
    "low_on_the_ramp": {"pose": {"x": 3.3, "y": 0}},
    "below_it": {"pose": {"x": 3.3, "y": -3}},
    "pavement": {"pose": {"x": 0, "y": 4}},
}


def ground() -> SceneFile:
    return scene(locations=ON_THE_GROUND, terrain=GROUND)


def edge(a: str, b: str, max_step_m: float):
    yard = ground()
    return first_step_on(yard, yard.locations[a].pose, yard.locations[b].pose, max_step_m)


def test_the_built_ground_is_as_high_as_the_structure_over_a_point():
    terrain = ground().terrain
    assert [built_height(terrain, x, 0) for x in (0, 4.5, 7)] == pytest.approx([0.0, 0.225, 0.45])
    assert built_height(terrain, 0, 4) == pytest.approx(0.10) and built_height(None, 0, 4) == 0.0
    down = {**GROUND, "ramps": [{**GROUND["ramps"][0], "along": "-x"}]}
    assert built_height(scene(terrain=down).terrain, 3.5, 0) == pytest.approx(0.375)  # it rises towards -x


def test_a_leg_up_a_ramp_and_onto_its_dock_stays_on_the_ground():
    assert edge("dock", "top", GO2.max_step_m) is None  # by the ramp's foot, and off its top at the dock's height
    assert edge("top", "dock", G1.max_step_m) is None
    flat = scene()
    assert first_step_on(flat, flat.locations["dock"].pose, flat.locations["shelf"].pose, 0.0) is None  # no terrain


def test_a_leg_off_the_side_of_a_dock_is_an_edge_too_high_for_any_robot():
    (x, y), height = edge("top", "beside", GO2.max_step_m)
    assert y == pytest.approx(-1.0) and 6 < x < 9 and height == pytest.approx(0.45)
    assert edge("beside", "top", GO2.max_step_m) is not None  # up is no better than down


def test_a_curb_is_an_edge_for_the_robot_that_cannot_take_it():
    assert edge("dock", "pavement", GO2.max_step_m) is None  # 10 cm: what the Go2 takes
    where, height = edge("dock", "pavement", G1.max_step_m)
    assert where == pytest.approx((0.0, 3.0)) and height == pytest.approx(0.10)


def test_the_side_of_a_ramp_counts_where_the_robots_sides_walk():
    """The leg meets the ramp's side where it is 4.5 cm high; the robot's far side meets it 30 cm up the slope."""
    assert edge("below_it", "low_on_the_ramp", 0.05) is not None
    (x, y), height = edge("below_it", "low_on_the_ramp", 0.05)
    assert (x, y) == pytest.approx((3.3 + CLEARANCE_M, -1.0)) and height == pytest.approx(0.09)
    assert edge("below_it", "low_on_the_ramp", 0.10) is None


def test_a_plan_whose_leg_leaves_the_dock_by_its_side_is_told_for_a_robot():
    off = plan(
        {"skill": "navigate", "params": {"to": "top"}},
        {"skill": "navigate", "params": {"to": "beside"}},
        {"skill": "navigate", "params": {"to": "pavement", "via": ["dock"]}},
    )
    assert check_plan(off, ground()) == []  # without a robot the ground is not judged
    (warning,) = check_plan(off, ground(), GO2.max_step_m)
    assert warning.code == "leg_crosses_step" and warning.where == [(7.0, 0.0), (4.5, -3.0)]
    assert warning.message.startswith("step 1 (navigate): the leg from top to beside goes over an edge of the ground")
    assert "45 cm high at (6.6, -1.0), the side of a ramp or of a raised area" in warning.message
    assert warning.message.endswith("the robot's walking takes 10 cm: add a waypoint with via")
    assert codes(check_plan(off, ground(), G1.max_step_m)) == ["leg_crosses_step"] * 2  # and the curb, for the G1


def test_the_yard_patrol_is_on_ground_the_go2_walks_and_the_g1_does_not():
    yard = load_scene(bundled_scenes()["yard_outdoor"])
    patrol = load_plan(bundled_plans()["yard_patrol"])
    assert check_plan(patrol, yard, GO2.max_step_m) == []
    curb = check_plan(patrol, yard, G1.max_step_m)
    assert codes(curb) == ["leg_crosses_step"] * 2 and all("10 cm high" in w.message for w in curb)  # up and down
    track = load_scene(bundled_scenes()["test_track"])
    (last,) = check_plan(load_plan(bundled_plans()["test_track"]), track, GO2.max_step_m)
    assert "from end_step_10 to end_step_15 goes over an edge of the ground 15 cm high" in last.message


# --- the samples -------------------------------------------------------------------------------------------------
@pytest.mark.parametrize(
    ("plan_name", "scene_name"),
    [("yard_patrol", "yard_outdoor"), ("demo_material_runner", "warehouse_small"), ("test_track", "test_track")],
)
def test_the_samples_that_work_are_clean(plan_name, scene_name):
    sample = load_scene(bundled_scenes()[scene_name])
    assert check_scene(sample) == []
    assert check_plan(load_plan(bundled_plans()[plan_name]), sample) == []


def test_the_samples_made_to_fail_say_how():
    fenced = check_scene(load_scene(bundled_scenes()["lab_geofence"]))
    assert codes(fenced) == ["outside_geofence"] and "workstation_B" in fenced[0].message
    blocked = load_scene(bundled_scenes()["lab_blocked"])
    crossing = check_plan(load_plan("tests/golden/plans/to_workstation.yaml"), blocked)
    assert codes(crossing) == ["leg_crosses_obstacle"]
