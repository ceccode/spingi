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

## Events from a program

A timeline is for a shift you run again and measure. When the events must come from a program as they happen, a camera system that raises an alarm, a typed command, the program is yours to write, and this server does not run it: `run_shift` here takes a timeline only. The program posts each event to a feed, and the shift takes it in between two steps or within half a second of a wait:

```python
import hmac
import json
import os
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread

from spingi import api

TOKEN = os.environ["CAMERA_TOKEN"]
feed = api.EventFeed()
queue = {"running": None, "waiting": []}


def seen(event):
    if event.kind == "shift.queue":  # what runs and what waits, at every change
        queue.update(running=event.data["running"], waiting=event.data["waiting"])


class Handler(BaseHTTPRequestHandler):
    def answer(self, status, body):
        data = json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        self.answer(200, queue)

    def do_POST(self):  # the camera system sends {"camera": "cam_door"}
        given = self.headers.get("Authorization", "")
        if not hmac.compare_digest(given.encode(), f"Bearer {TOKEN}".encode()):
            return self.answer(403, {"error": "not authorized"})
        try:
            body = json.loads(self.rfile.read(min(int(self.headers.get("Content-Length", 0)), 4096)))
            feed.post("alarm", camera=body["camera"])
        except (ValueError, KeyError, TypeError) as problem:
            return self.answer(400, {"error": str(problem)})
        self.answer(202, {"queued": True})


if __name__ == "__main__":
    server = ThreadingHTTPServer(("127.0.0.1", 8765), Handler)
    Thread(target=server.serve_forever, daemon=True).start()
    report = api.run_shift("stock_room", "8h", events=feed, on_event=seen)
    print(report.status, report.shift_dir)
```

- Run it where the package is installed: `uv run --with "spingi[sim]" python connector.py`, in the working folder.
- `feed.post(name, **data)` takes the name and the data a trigger matches, from any thread, and refuses what a site could not hold. The event's time is the moment it is posted.
- A shift that listens runs in real time: eight hours take eight hours, and a mission takes as long as the robot walks. In simulation a little longer: the robot's clock falls behind the wall clock while the robot moves, about a fifth when it walks, and the report's times are the robot's. The report says `live`, and the shift cannot be run again with the same result. Measure with a timeline first.
- The shift's log tells the queue at every change, `shift.queue`: what runs and what waits, most urgent first. That is the state to show a person.
- The shift ends when its time is over, when the feed is closed and nothing else is due, or at Ctrl+C, which stops the robot; the report is written each time.
- Without Python: `spingi shift <site> --events -` reads one JSON line per event on standard input, `{"name": "alarm", "data": {"camera": "cam_door"}}`, and prints the queue.
- The runtime opens no port and checks no sender. Who may post an event is the program's to decide, as the token does here.

## Say to the person

- An interrupted patrol is not resumed.
- Walking is chaotic: how a shift ends in `physics` moves with the seed. Run several seeds before you state a rate.
- What a walk costs the battery and how fast the dock charges are placeholders until they are measured on a robot.
- A shift that takes events from a program moves the robot with nobody asking: say so, and say who can send them.
- A spoken command is an event once a program of the person's turns the words into a name. Spingi does not listen.
