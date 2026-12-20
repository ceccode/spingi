# A shift: one robot on duty for hours

A run is one plan, from the scene's start pose. A **shift** keeps one robot in its scene for hours: it runs the **missions** a schedule or an event makes due, each a plan with its own episode, and goes back to its dock to charge in between. Use it for a patrol that repeats, and for a robot that leaves its patrol to look when an alarm comes.

## What you write

Three kinds of file in the working folder, written with your own file tools. This server reads them and writes none of them.

- `plans/<name>.yaml`: one plan per mission. Check each with `validate_plan`.
- `sites/<name>.yaml`: the site, below.
- `events/<name>.yaml`: a timeline of what happens outside the robot, only if the site waits for events.

The scene is a sample or one you saved with `save_scene`. It needs a location where the robot starts: missions begin there.

## Two missions

A round of the stock room of the `scene` guide, and a look at the bench by its door:

```yaml
id: check_rack
steps:
  - skill: navigate
    params: { to: rack_A }
  - skill: inspect
    params: { target: rack_A, checks: ["present:crate"] }
  - skill: navigate
    params: { to: dock }
```

```yaml
id: check_bench
steps:
  - skill: navigate
    params: { to: bench }
  - skill: inspect
    params: { target: bench }
```

A mission that answers an event needs an `inspect` at the place: the report times every event to the first look at its place. A mission need not end where it began: the robot is brought back by a **transit**, a `navigate` the shift writes, checks and records like any run.

## The site

```yaml
scene: stock_room
robot: g1                        # g1 or go2
dock: dock                       # a location of the scene; default: where the robot starts
missions:
  round:       { plan: check_rack, priority: 1 }
  check_bench: { plan: check_bench, priority: 5 }      # more urgent than the round
triggers:
  - { every: 15m, mission: round }                     # a schedule; first: 5m delays the first one
  - { on: alarm, where: { camera: cam_door }, mission: check_bench }     # an event, matched key by key
battery: { floor_pct: 20 }       # a mission starts only if the charge stays above this
```

- A duration is a number of seconds, or text such as `90s`, `15m`, `8h`.
- The queue goes by `priority` (0 to 100, default 0), then by arrival. A mission of higher priority interrupts the running one between two steps, never inside one. An interrupted mission of the schedule is not resumed: the next one on the schedule replaces it. One that answers an event goes back in the queue and runs again from its start.
- Every mission begins where the robot starts, the one for an alarm too: the robot first walks back there, then runs the check.
- An unknown key is an error, as in a scene.

`validate_site` says whether the shift can run: every plan valid for the scene and the robot, a location where the robot starts, a way between it and the dock that this robot can walk, every mission within one charge above the floor. Fix every error it lists before running.

## The timeline

In simulation the events come from a file, so that a shift can be run again and measured:

```yaml
events:
  - { at: 40s, name: alarm, data: { camera: cam_door } }      # written with its time
draw:
  - { name: alarm, count: 3, every: 15m, between: [5m, 14m], data: { camera: [cam_door] } }
```

A `draw` with `every` puts one event in each of the first `count` periods, at a time drawn in that window of the period. Without `every` it puts `count` events between the two times of `between` (default: the whole shift). A value of `data` given as a list is drawn from it. The times come from the shift's `seed`: the same seed gives the same shift.

## Run it and read it

`run_shift` takes the site, `hours` (1 by default, at most 24 hours), the `events` and a `mode`, from cheap to real as for a plan: `kinematic`, then `physics`, then `realistic`. The time is the robot's, simulated: an hour of a patrol every 15 minutes takes about 20 seconds, eight hours about two minutes, so a long shift needs a longer tool timeout in the client. Each mission and transit is reported as it starts.

The result:

- `status`: `completed`; `estop`, a fall or a safety stop ended the shift; `stranded`, the robot had no way back; `aborted`; `error`. `ok` is a completed shift with no mission failed, refused or left waiting.
- The missions: `due`, `started`, `succeeded`, `failed`, `interrupted`, `refused`, `not_started`, and how late the latest one started (`late_max_s`).
- `battery_min_pct` against `floor_pct`, and the `charges` on the dock.
- `episodes`: every mission and transit in order, each with its run id. `get_episode`, `get_events` and `get_episode_frame` take it, as for a run. With `zip_episodes` each has an `archive` to drop on the viewer.
- `events`: what became of each one. `answered`: the robot looked, `to_look_s` after the event, at `looked_at`. `no_look`: its mission ended without a look. `waiting`: the shift ended first. `refused`: the robot had no way to begin. `unmatched`: no trigger waits for it. The totals give the median, the 95th percentile and the largest time to a look.

## Say to the person

- An interrupted patrol is not resumed.
- Walking is chaotic: how a shift ends in `physics` moves with the seed. Run several seeds before you state a rate.
- What a walk costs the battery and how fast the dock charges are placeholders until they are measured on a robot.
- An event a program sends while the shift runs, or a spoken command, is not a shift yet: see the `workflow` guide.
