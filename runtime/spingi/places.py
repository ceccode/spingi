"""A way between the places of a scene, for a robot that is not where its next plan begins (ADR-0032).

Spingi has no path planner. The places of a scene are its named locations; two places are joined when the straight
leg between them clears every obstacle, by the test `spingi check` uses (`scene_check.first_obstacle_on`). The way
from where the robot stands to a place is the shortest chain of such legs, so every leg is one the author of a plan
could have written. Plane geometry only: a kerb the robot cannot climb is not an obstacle here.
"""

from __future__ import annotations

import heapq
import math

from spingi.core.types import Pose2D
from spingi.scene_check import first_obstacle_on
from spingi.scenes import SceneFile, ScenePose

Where = ScenePose | Pose2D


def start_location(scene: SceneFile) -> str | None:
    """The location the robot starts at, within its tolerance: where plans are written to begin."""
    return at_location(scene, scene.robot.pose)


def at_location(scene: SceneFile, where: Where) -> str | None:
    """The location `where` stands at, within the location's tolerance, or None between places."""
    near = [(_dist(where, loc.pose), name) for name, loc in scene.locations.items()]
    near = [(d, name) for d, name in near if d <= scene.locations[name].tolerance_m]
    return min(near)[1] if near else None


def clear(scene: SceneFile, a: Where, b: Where) -> bool:
    """Whether a robot can walk straight from `a` to `b` without touching an obstacle."""
    return first_obstacle_on(scene, a, b) is None


def way(scene: SceneFile, origin: Where, goal: str) -> list[str] | None:
    """The places to walk through, in order and ending with `goal`, from `origin` by the shortest chain of clear
    legs: `[]` when the robot is already there, None when there is no way. A robot between places first walks to a
    place it can reach in a straight line."""
    if goal not in scene.locations:
        raise KeyError(f"no location '{goal}' in the scene")
    here = at_location(scene, origin)
    if here == goal:
        return []
    poses = {name: loc.pose for name, loc in scene.locations.items()}
    best: dict[str, float] = {}
    came_from: dict[str, str | None] = {}
    frontier: list[tuple[float, str, str | None]] = []
    if here is not None:
        frontier.append((0.0, here, None))
    else:
        frontier += [(_dist(origin, p), name, None) for name, p in poses.items() if clear(scene, origin, p)]
    heapq.heapify(frontier)
    while frontier:
        cost, name, parent = heapq.heappop(frontier)
        if name in best:
            continue
        best[name], came_from[name] = cost, parent
        if name == goal:
            break
        for other, p in poses.items():
            if other not in best and clear(scene, poses[name], p):
                heapq.heappush(frontier, (cost + _dist(poses[name], p), other, name))
    if goal not in best:
        return None
    path = [goal]
    while came_from[path[-1]] is not None:
        path.append(came_from[path[-1]])  # type: ignore[arg-type]
    path.reverse()
    return path[1:] if here is not None else path


def length(scene: SceneFile, origin: Where, names: list[str]) -> float:
    """The metres of a walk from `origin` through `names`, in straight legs."""
    total, at = 0.0, origin
    for name in names:
        p = scene.locations[name].pose
        total, at = total + _dist(at, p), p
    return total


def _dist(a: Where, b: Where) -> float:
    return math.hypot(a.x - b.x, a.y - b.y)
