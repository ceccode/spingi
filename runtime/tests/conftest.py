from __future__ import annotations

import json
from pathlib import Path

import pytest
import yaml

from spingi.adapters.fake import FakeAdapter
from spingi.core.events import EventLog
from spingi.core.executor import Executor
from spingi.core.human import ScriptedHuman
from spingi.core.plan import Step
from spingi.core.types import Location, ObjectRef, Pose2D, Pose3D, RobotState, WorldState
from spingi.perception.fake import FakePerceiver
from spingi.places import clear
from spingi.robots import get_profile
from spingi.scenes import ScenePose, load_scene
from spingi.skills import default_registry


def world(**kw) -> WorldState:
    """Convenience WorldState: three known locations, robot at the dock, optional objects."""
    locations = {
        "dock": Location(name="dock", pose=Pose2D(x=0, y=0, yaw=0)),
        "shelf_A": Location(name="shelf_A", pose=Pose2D(x=0, y=2, yaw=1.57)),
        "workstation_B": Location(name="workstation_B", pose=Pose2D(x=6, y=0.5, yaw=0)),
    }
    objects = kw.pop("objects", {})
    robot = kw.pop("robot", RobotState(pose=Pose2D(x=0, y=0, yaw=0)))
    return WorldState(locations=locations, objects=objects, robot=robot, **kw)


def out_of_place(**kw) -> Step:
    """A valid step whose precondition fails at run time, whatever is retried: in `world()` the robot stands at the
    dock, and inspecting shelf_A needs it at the shelf. Keyword arguments go to the Step (on_failure, deadline_s)."""
    return Step(skill="inspect", params={"target": "shelf_A"}, **kw)


def red_box(with_pose: bool = True) -> ObjectRef:
    return ObjectRef(id="red_box_01", cls="red_box", marker_id=7, pose=Pose3D(x=0, y=2.4, z=0.9) if with_pose else None)


def transit_legs_not_to_walk(report) -> list[str]:
    """The straight legs of a shift's transits that touch an obstacle or go over an edge of the ground the shift's
    robot does not take, read from what each transit episode holds: where the robot stood when it began, the places
    its one navigate step goes through, the scene's copy."""
    max_step_m = get_profile(report.robot).max_step_m
    crossed = []
    for episode in (e for e in report.episodes if e.kind == "transit"):
        folder = Path(episode.episode_dir)
        scene = load_scene(folder / "scene.yaml")
        params = yaml.safe_load((folder / "plan.yaml").read_text())["steps"][0]["params"]
        robot = json.loads((folder / "trajectory.jsonl").open().readline())["robot"]
        at = ScenePose(x=robot["x"], y=robot["y"])
        for name in [*params["via"], params["to"]]:
            to = scene.locations[name].pose
            if not clear(scene, at, to, max_step_m):
                crossed.append(f"{episode.run_id}: ({at.x:g}, {at.y:g}) to {name}")
            at = to
    return crossed


@pytest.fixture
def registry():
    return default_registry()


@pytest.fixture
def make_executor(registry):
    def _make(
        adapter: FakeAdapter | None = None,
        human: ScriptedHuman | None = None,
        perceiver: FakePerceiver | None = None,
        **kw,
    ) -> tuple[Executor, FakeAdapter, EventLog]:
        adapter = adapter or FakeAdapter()
        log = EventLog(run_id="r-test")
        executor = Executor(
            registry=registry,
            robot=adapter,
            perceiver=perceiver or FakePerceiver(),
            human=human or ScriptedHuman(default="abort"),
            log=log,
            **kw,
        )
        return executor, adapter, log

    return _make
