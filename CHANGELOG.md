# Changelog

What changed for people who use Spingi, newest first. Decisions and their reasons are in the [ADRs](adr/README.md); the milestones are in the [spec](docs/runtime-spec.md#12-milestones).

## Unreleased

A coding agent checks a site and runs a shift through the MCP server (ADR-0038). A program sends events to a running shift and reads its queue (ADR-0040). In real time the simulator keeps the wall clock's pace (ADR-0041).

### Added

- **Shifts from the MCP server.** Two tools: `validate_site` says whether a shift can run on a site, every reason at once, and `run_shift` keeps one robot on duty for up to 24 hours of robot time, one by default, with a timeline of events if the site waits for some. It reports each mission as it starts and returns the shift report. `get_episode`, `get_events` and `get_episode_frame` take the run id of a mission. The site, the scene and the plans it names and the timeline are read only in the working folder and among the samples.
- **A guide for shifts**, `get_guide` topic `shift`: the site and the timeline formats, how to read the report, what to say to the person. Its examples are run by a test.
- In the API: `check_site(..., confined=)` and `run_shift(..., confined=)` hold a site and every file it names to the working folder and the samples, for a caller that passes on a site it did not write; `locate_timeline`.

- **Events from a program, while the shift runs.** `spingi shift <site> --events -` takes one JSON line per event on standard input, and `api.EventFeed`, passed as `events` to `run_shift`, takes them from a Python program, from any thread. An event's time is the moment it is posted. A shift that listens runs at the pace of the wall clock, and its report says `live`.
- **The queue of a shift, as it changes.** The shift's log has a `shift.queue` line at every change, what runs and what waits, and a live shift prints it on the terminal. A line that is not an event is logged as `event.invalid`, with its reason.
- **A connector in the `shift` guide**: a local webhook that posts a camera's alarms and serves the queue, 47 lines, run by a test.

### Changed

- **Real time in simulation is real time.** `spingi run --realtime`, `--view` and a shift that listens keep the wall clock's pace: a step sleeps what its computing left of it. Before, the robot's clock fell behind by 14 % gliding and 20 % walking while the robot moved; now it keeps within half a percent on a laptop.
- An event's text is made inert before `spingi shift` prints it: control characters from outside do not reach the terminal.
- `episode_summary`, `events` and `frame` find a mission of a shift by its run id. Before, only its folder found it.
- The `workflow` guide sends an agent to the `shift` guide and the two tools, no longer to `spingi shift` on the command line.

## 0.6.0 (2026-12-19)

An alarm becomes a mission that can interrupt the one in progress (ADR-0035), a leg knows the edges of the ground (ADR-0036), and a walking Go2 no longer gets a foot caught in the ground (ADR-0037).

### Added

- **Events as triggers.** A trigger of a site waits for an event from outside the robot: `{ on: alarm, where: { camera: cam_east }, mission: check_east }`. The first trigger that matches takes the event; an event no trigger waits for is recorded as `unmatched`. The published site schema says a trigger is a schedule (`every`) or an event (`on`).
- **A timeline for a simulated shift.** `spingi shift <site> --events <timeline>` says what happens outside the robot: events written with their time, and events drawn from the shift's `--seed` (so many, in a window of every period, a value chosen from a list), so the same seed gives the same shift. Timelines are found like sites: a file, a name in `events/` of the working folder, or a sample. The shift keeps a copy as `events.yaml`.
- **Interruption between two steps.** A mission of higher priority interrupts the running one between two steps, never inside one. Its episode ends as `aborted` with reason `preempted`, in the format of every episode. An interrupted mission of the schedule is not resumed; an interrupted mission that an event queued goes back in the queue and runs again from its start. The line of an interrupted mission reads `PREEMPTED`.
- **What became of every event.** `shift.json` lists the events with their outcome (`answered`, `no_look`, `waiting`, `refused`, `unmatched`), when and where the robot looked, and the time from each event to the first look at its place: the first `inspect` that succeeds in its mission. The totals give the median, the 95th percentile and the largest, and count the missions `interrupted` and `refused`. `shift.jsonl` gains `event.received`, `event.unmatched`, `event.answered`, `mission.queued`, `mission.interrupted` and `mission.refused`.
- Samples: the site `yard_alarms`, its timeline `yard_alarms` and the plans `yard_check_pump`, `yard_check_dock_b` and `yard_check_door`. `spingi shift yard_alarms --events yard_alarms --for 7h` is twenty alarms, one in each of the first twenty patrols of the yard. Gliding, all twenty are looked at in the right place, within two minutes at the 95th percentile (measured: 94 s over three seeds). Walking (`--mode physics`), 29 shifts of 30 get through them and 580 of the 581 alarms received are looked at, each in the right place, within 143 s at the 95th percentile. The other shift ends at its first alarm, with the Go2 tipped over past the 10 cm curb (ADR-0037). None ends because of the way home (ADR-0036).
- **A warning for a leg over an edge of the ground.** `spingi check --plan` and `validate_plan` warn about a `navigate` leg that goes over the side of a ramp or the edge of a raised area higher than the robot's walking takes (`leg_crosses_step`), on the leg's line or within 0.3 m of it. Each robot profile says how high, `max_step_m`: 10 cm for the Go2, 5 cm for the G1, as they walk in simulation. Slopes are not judged.
- In the API: `run_shift(..., events=)` and `TimelineError`.

### Changed

- **A transit goes over no edge of the ground its robot cannot walk.** The legs a shift generates clear the obstacles and now also the edges higher than the robot's walking takes: in the yard the way between the loading dock and the dock is by the foot of the ramp, no longer off the ramp's side. A site whose dock the robot can reach only over such an edge is refused, and a robot with no other way is `stranded`.
- Plans that passed `spingi check` clean can have the new warning: `yard_patrol` for the G1 (the 10 cm curb, twice) and the 15 cm step of the test track for the Go2.
- **Priority interrupts**, also between two missions of the schedule: a mission of higher priority no longer waits for the running one to end. No sample had two priorities.
- In the shift report `failed` no longer counts the missions that were interrupted, and `ok` also needs no mission refused.
- A mission stays in the queue until it starts: one that is due again while it waits for its charge is merged with the one waiting, and no longer runs a second time right after it.

### Fixed

- **A walking Go2 no longer gets a foot caught in the ground.** With `--physics`, a hard step could sink a foot its whole radius into the ground's height field, where the simulator pinched it between two cells: the robot stood stuck or went down at the end of a walk, most often on its dock. The ground's contact now has half the time constant (`solref` 0.01) and stops a foot within a physics step. Walking, 29 of 30 seven-hour shifts of `yard_alarms` complete, where 21 did, and the yard patrol passes its benchmark 30 times in 30. Every walking run differs from before, since a contact number changed. On the test track the Go2 now clears the 15 cm step, above what its profile says it takes, 76 times in 130 instead of 98: the earlier figure held only from the exact spot the plan starts that step from (ADR-0037).
- **A walking Go2 no longer stops a few centimeters short of a waypoint.** The last stretch of a walk asked for 0.15 m/s, and both Go2 policies were trained to stand on any command of 0.2 m/s or less: about one walk in a hundred ended `stuck` 6 to 9 cm short and was walked again. The Go2's slowest command is now 0.25 m/s, a figure of its profile, and its walking policy carries the approach to its end. The G1 keeps 0.15 m/s, at which it arrives nearer its waypoint (ADR-0037).

## 0.5.0 (2026-12-14)

### Changed

- The simulator runs on MuJoCo 4.1, and the `sim` extra no longer keeps it out: it asks for `mujoco>=3.3.6` (ADR-0034). MuJoCo 4.1 took away the weight that let the ground's contact stiffness win over the feet's, so a walking robot now takes the ground's. The robot touches the ground as before, but a walking run is chaotic: the same seed no longer gives the run it gave with 0.4.0. Over many seeds the Go2 does as well: on the test track 100 of 130 runs succeed on MuJoCo 3.14 (101 before) and 98 on 4.1.
- The extra's lower limit was `mujoco>=3.2`, but MuJoCo before 3.3.6 never opened a scene.

## 0.4.0 (2026-12-12)

A robot can stay on duty: one robot serves a schedule of missions for hours, and goes back to its dock to charge in between (ADR-0032).

### Added

- **Shifts.** `spingi shift <site> --for 8h` keeps one robot in its scene and runs the missions a **site** file schedules (`every: 15m`), each a validated plan with its own episode, its times from zero. `--check` says first whether the shift can run. The report goes to `runs/<shift id>/shift.json`: every mission and transit with when it was due, started and ended, the charges, the battery, the totals.
- A sample site, `yard_shift`: the Go2 patrols the yard every 15 minutes. `spingi sites` lists the sites, `--show NAME` prints one; the site schema is published as `docs/schemas/site.schema.json`.
- **Transits.** A robot that is not where missions begin, or must go back to its dock, walks there over the shortest chain of straight legs between the scene's locations that clear the obstacles; every transit is a validated plan with its own episode.
- **Dock and battery.** Between missions the robot charges on its dock; a mission that would take the battery under the site's floor waits for the charge. The robot profiles carry the battery figures, still placeholders: 0.5 % per metre walked, 0.05 % per second on the dock.
- In the API: `run_shift`, `arun_shift`, `check_site`, `sites`, `read_site`, `locate_site`, `site_schema`.

### Changed

- A walking robot whose base stays under its walking policy's down height for a second has fallen, even if it has not tipped over (ADR-0033): 22 cm for the Go2, 55 cm for the G1. The run ends as `estop` with `robot.fell`, its reason says so, and a shift ends as `ESTOP` instead of `STRANDED`.
- The adapter port has two more methods, `wait(seconds, charging)` and `begin_recording(record_dir, log)`: an adapter written outside Spingi needs them to serve a shift. `run_session` is now `open_robot`, `run_plan` and `write_run`, composed as before: a run is the same run.

### Fixed

- The `sim` extra asks for MuJoCo below 4.1. MuJoCo 4.1.0 (1 December) refuses an attribute the ground's contacts use, so a fresh install of 0.3.0 with the simulator cannot open a scene: install 0.4.0, or `mujoco<4.1`.

## 0.3.0 (2026-11-25)

What the first patrol an agent wrote for a real request showed: the default simulation hid two mistakes, and the program around the runs had to read lines meant for a person.

### Added

- `spingi check --plan` and `validate_plan` warn about **time**: a `navigate`, or the whole plan, with less time than a robot that walks needs. Walking takes up to twice the distance over the speed, and a `navigate` has 60 s unless the step gives it a `deadline_s`; a run that succeeds with the gliding base ends as `DEADLINE` with `--physics`.
- They warn about **tags**: an `inspect` or a `detect` of a class whose objects have no `marker_id`. With `--perception markers` and `--realistic` the camera recognises an object by its tag alone, so `present:` never passes and `absent:` always does.
- `spingi run --json` prints the run's report as one JSON object and nothing else, for a program to read: what `spingi.api.run` returns. A file refused before the run gives `ok: false`, the status and its `errors`.
- In the API, each step of a run's summary has the `anomalies` of its inspection, and `RunReport.of(result)` makes the report of a session a program ran itself.
- The guides tell an agent that a plan is not done at `kinematic`, how much time a walk needs, and how to write a program that starts runs.

### Changed

- `spingi check --strict` exits with status 1 for the two new warnings: a plan that passed it may no longer.

## 0.2.1 (2026-11-24)

### Added

- `spingi --version` prints the installed version, the first thing a bug report needs.

## 0.2.0 (2026-11-24)

The first version on PyPI: Spingi installs with one line, simulates without the repository, and can be used from a coding agent.

### Added

- **On PyPI**: `uv tool install "spingi[mcp]"` or `pip install "spingi[sim]"`. A release is a tag, published through trusted publishing (ADR-0031).
- The package carries the robot models, the walking policies, the tag images and the sample scenes and plans: an installed `spingi` simulates without the repository (ADR-0027).
- A plan or a scene can be named instead of pointed at: `spingi run demo_inspection_round --adapter sim` runs from any folder. `spingi scenes` and `spingi plans` list the samples, `--show NAME` prints one.

- `spingi check <scene> [--plan P]` says what a robot would meet before anything runs: a place outside the geofence or inside a box, a leg that crosses an obstacle, an object hidden inside one, an object or an inspection with nothing in view, a stop without a landmark (ADR-0028).
- `spingi map <scene>` draws a scene from above as a PNG, with the warnings in red.
- The schema of a scene file is published as `docs/schemas/scene.schema.json`.
- A public Python API, `spingi.api` (ADR-0029): `check_scene`, `check_plan`, `run`, `bench`, `episode_summary` and the rest, by name, with plain data back. It is the stable interface; the rest of the package is internal.

- **An MCP server for coding agents**, `spingi mcp` (ADR-0030): from Claude Code, Codex, OpenCode or any other MCP client an agent models a place as a scene, writes a plan, checks both, runs it in simulation and reads what happened. Seventeen tools, four guides, simulation only. See `docs/agents.md`.

### Changed

- **A scene file with a key nobody declares no longer runs** (ADR-0028). `obstacle:` for `obstacles:`, or `max_sped:` in `safety:`, used to be dropped in silence; now the run ends as `INVALID_SCENE` naming the key. Numbers must be numbers: `true` and `"1"` are refused. A route must name locations of its scene.
- A file that is not a scene ends the command in one line with every problem, instead of a traceback.
- A plan or scene that is neither a file nor a sample ends the command in one line that lists the samples, instead of a traceback.

- The repository says how to get the code, how to contribute and how to report a problem: `CONTRIBUTING.md`, a code of conduct, issue and pull request templates, this changelog.
- The package and the command line describe Spingi as a runtime for legged robots, humanoids and quadrupeds.

- An object's position in a scene must give its height, `z`: it always had to, and the error now says so.

### Fixed

- The skills table of the runtime README lost its last two rows (`wait_for_human`, `say`) to a blank line.
- `make demo-sim-go2`, `make demo-yard`, `make demo-track` and `make schemas` work from the repository root.

## 0.1.0 (2026-10-02 to 2026-11-23, never tagged)

The first public version, used from a clone of the repository.

- **Runtime.** Plans as YAML lists of skills (`navigate`, `detect`, `pick`, `place`, `inspect`, `wait_for_human`, `say`) run on a robot adapter with retries, operator escalation and deadlines; a safety monitor on the robot's clock with geofence, speed cap, battery minimum and watchdog; an e-stop ends the run.
- **Robots.** Profiles with capabilities: the Unitree G1 humanoid and the Unitree Go2 quadruped, which has no arm.
- **Simulation.** A fake adapter for logic and a MuJoCo adapter: kinematic by default, walking with learned controllers with `--physics`, drifting odometry corrected by AprilTag landmarks and a noisy camera with `--realistic`; indoor scenes and outdoor ground with surfaces, ramps and kerbs.
- **Episodes.** Every run leaves an episode (events, trajectory, frames, optionally the head camera's video) that the Spingi Viewer replays in the browser; `spingi replay` runs it again, `spingi export lerobot` turns episodes into a LeRobotDataset v3.0.
- **Measurement.** `spingi bench` runs a plan many times and checks the sim-to-real gate.
- **Planning.** `spingi plan` turns a request in plain language into a validated plan with Claude; `spingi eval-planner` measures it on ten golden requests.
- **Operator console** in the terminal, with Ctrl+C as the stop button.
