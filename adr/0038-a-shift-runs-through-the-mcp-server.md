# 0038: A shift is checked and run through the MCP server, on files held to the working folder

Status: Accepted · Date: 2026-12-20 · Milestone: A2 · Amends [0030](0030-agents-use-spingi-through-mcp-in-simulation.md)

## Context
ADR-0030 gave a coding agent seventeen tools, all about one plan in one run. Since ADR-0032 and ADR-0035 Spingi also keeps a robot on duty for hours, on a schedule and answering alarms, and the server had no tool for it. The `workflow` guide sent the agent to the command line, `spingi shift`: an agent held to MCP tools does not have it, and an agent with a shell runs it outside every limit of ADR-0030. A patrol that answers alarms is what people ask a robot for first.

Three facts shape the tools. A shift is long: gliding, an hour of the yard patrol every 15 minutes takes about 20 s on a laptop and eight hours about 110 s, and Codex gives a tool 60 s unless told otherwise. Its report is the largest result the server returns: 19 kB for those eight hours, 49 kB for seven hours with twenty alarms. And a site is a file that names other files, a scene and one plan per mission, which the shift layer opened wherever they were: holding the site to the working folder did not hold what it names.

## Decision
- **Two tools over the public API.** `validate_site` says whether a shift can run on a site, every reason at once (`api.check_site`). `run_shift` runs it (`api.arun_shift`) and returns the shift report as the API gives it. The server adds no logic of a shift.
- **The agent writes the files, the server reads them.** A site, the plans of its missions and a timeline are samples, or files in the working folder's `sites/`, `plans/` and `events/` that the agent writes with its own file tools. No tool saves them: the clients this server is for are coding agents, which write files.
- **Held to the folder, all the way down.** `check_site` and `run_shift` of the API take `confined`: the site, the scene and the plans it names and the timeline must then be in the working folder or among the samples, links followed. The check lists a file outside as one of its errors; a run refuses it before a robot is opened. The server always asks for it. The command line does not: there a person names the files.
- **At most 24 hours, one by default.** `hours` is robot time. An hour answers within a client's default timeout; 24 hours take about six minutes. A longer shift is for the command line or the API.
- **One at a time, with runs.** A shift waits for a run in progress and a run for a shift. A canceled call stops the robot and the shift's report is still written.
- **Progress is each mission and transit as it starts**, with its name. How many there will be is not known, so no total is given.
- **A mission is read like a run.** Its episode is in the shift's folder, `runs/<shift>/<run id>`. `episode_summary`, `events` and `frame` of the API find a run id there too, so `get_episode`, `get_events` and `get_episode_frame` take the run ids of a shift report. `latest` stays the latest run on its own.
- **A fifth guide, `shift`**: the site and the timeline formats, how to read the report, what to say to the person. The `workflow` guide points to it instead of the command line.
- **The rest of ADR-0030 holds**: simulation only, the fixed answer for the operator (`on_failure`), no network, no tool that moves the robot outside a plan.

## Consequences
- **An agent asked for a patrol that answers alarms stays inside the server.** Tried over stdio as a client launches it, with a site of the yard (a patrol every 15 minutes, a check at the pump for its camera's alarm) and four alarms drawn by a timeline, for one hour. Gliding: 21 s, the four alarms looked at, each mission reported as it started and read back by its run id. Walking: 25 s, the four alarms looked at, and the last patrol still waiting for charge when the hour ended, which the report says (`ok` false, one `not_started`). Eight hours of the patrol alone, gliding: 110 s, 32 rounds of 32.
- **A long shift needs a longer tool timeout in the client**, as a long benchmark does: [docs/agents.md](../docs/agents.md) says how. The default hour does not.
- **The report comes whole.** A client that caps the size of a tool's result may refuse a day with many alarms. The same report is in `shift.json` in the shift's folder; a shorter form of it is not built.
- **A client with no file tools runs only the sample sites.** Tools that save a site, a plan and a timeline would lift that, when someone needs it.
- **The public API grows by what the server needed**, for every caller: `confined` on `check_site` and `run_shift`, `locate_timeline`, a run id found inside a shift.
- **Not here**: an event sent while the shift runs and the queue on the console (phase 3 of the mission layer); sites listed and read through tools.
- **Ten new tests**: a site checked in the shift's own words, a shift on the in-memory robot with its progress and a mission read by its run id, the alarms of a timeline, the length the server takes and the turn it waits, the site and every file it names held to the folder (also through a link), the guide's site, plans and timeline run as written, the guide's numbers against the code.
