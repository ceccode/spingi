# Architecture Decision Records

Every significant architectural decision is a file in this folder: `NNNN-title.md`. Fixed, short format: context, decision, consequences. A decision is changed by writing a new ADR that supersedes it, not by editing the old one.

| ADR | Title | Status | Milestone |
|-----|-------|--------|-----------|
| [0001](0001-no-ros2-in-core.md) | No ROS2 dependency in the core | Accepted | M0 |
| [0002](0002-python-pydantic-asyncio-stack.md) | Pure Python, pydantic, asyncio; MuJoCo for CI | Accepted | M0 |
| [0003](0003-llm-proposes-runtime-disposes.md) | The LLM proposes a declarative plan, the runtime executes it | Accepted | M0 |
| [0004](0004-plans-and-scenes-as-yaml.md) | Plans and scenes as YAML data, without control flow | Accepted | M0 |
| [0005](0005-jsonl-event-log-as-source-of-truth.md) | Append-only JSONL event log as the single source of truth | Accepted | M0 |
| [0006](0006-kinematic-sim-adapter-with-g1-model.md) | Kinematic SimAdapter in MuJoCo with the G1 model from mujoco_menagerie | Accepted, amended by 0015 | M1 |
| [0007](0007-predefined-kinematic-grasp.md) | Predefined grasp on standard containers, simulated kinematically | Accepted | M2 |
| [0008](0008-terminal-operator-console.md) | Operator console v0 in the terminal | Accepted | M2 |
| [0009](0009-lerobot-export-derived-format.md) | Episodes stay the source of truth; LeRobot v3.0 is an export | Accepted | M2 |
| [0010](0010-llm-planner-structured-output.md) | LLM planner with structured output, validated like any plan | Accepted | M3 |
| [0011](0011-robot-time-and-terminal-estop.md) | Robot time, terminal e-stop and latched safety stops | Accepted | M3+ |
| [0012](0012-robot-profiles-and-capabilities.md) | Robot profiles and capabilities; the Go2 quadruped as a second robot | Accepted | M3+ |
| [0013](0013-locomotion-vendor-controller.md) | Locomotion from the vendor's controller; the simulator stays kinematic | Proposed; simulator part superseded by 0015 | M4.0 |
| [0014](0014-runtime-on-a-laptop-then-on-board.md) | The runtime on a laptop in the lab, on-board for a pilot | Proposed | M4.0 |
| [0015](0015-physics-locomotion-and-outdoor-ground.md) | Physics locomotion and outdoor ground in the simulator | Accepted, amended by 0016, 0033, 0034 and 0037 | M4.0 |
| [0016](0016-drifting-odometry-landmarks-and-camera-noise.md) | What the robot knows: drifting odometry, landmarks and a noisy camera | Accepted | M4.0 |
| [0017](0017-head-camera-video.md) | What the robot sees, continuously: the head camera as a video | Accepted | M4.0 |
| [0018](0018-viewer-checks-at-load-and-modules.md) | The viewer checks an episode once, when it loads, and is split by reason to change | Accepted | M4.0 |
| [0019](0019-biome-for-the-viewer.md) | Biome formats and lints the viewer | Accepted | M4.0 |
| [0020](0020-sim-adapter-delegates.md) | SimAdapter delegates contacts, objects, frames and videos | Accepted, amended by 0023 | M4.0 |
| [0021](0021-a-test-file-for-every-module.md) | Every module has its own tests | Accepted | M4.0 |
| [0022](0022-browser-tests-in-ci.md) | The viewer is tested in a browser, in CI | Accepted | M4.0 |
| [0023](0023-adapters-declare-what-a-run-leaves.md) | Adapters declare what a run leaves for its episode | Accepted | M4.0 |
| [0024](0024-the-fake-camera-sees-what-the-sim-camera-sees.md) | The fake adapter's camera sees what the simulator's sees | Accepted | M4.0 |
| [0025](0025-plans-name-only-locations-of-the-scene.md) | A plan names only locations its scene has | Accepted | M4.0 |
| [0026](0026-unknown-keys-in-plans-are-errors.md) | An unknown key in a plan is an error, never a default | Accepted | M4.0 |
| [0027](0027-the-wheel-carries-the-simulators-assets.md) | The wheel carries the simulator's assets; samples have names | Accepted | A1 |
| [0028](0028-scenes-are-checked-like-plans.md) | A scene is checked like a plan: one schema, unknown keys are errors, geometry is looked at | Accepted | A1 |
| [0029](0029-spingi-api-is-the-public-python-surface.md) | `spingi.api` is the public Python surface; the command line and the MCP server are skins over it | Accepted | A1 |
| [0030](0030-agents-use-spingi-through-mcp-in-simulation.md) | Coding agents use Spingi through an MCP server, in simulation only | Accepted, amended by 0038 | A1 |
| [0031](0031-a-release-is-a-tag.md) | A release is a tag: PyPI through trusted publishing, notes from the changelog | Accepted | A1 |
| [0032](0032-one-robot-serves-a-shift-of-missions.md) | One robot serves a shift of missions: a schedule, a dock, one episode per mission | Accepted | A2 |
| [0033](0033-a-robot-held-low-has-fallen.md) | A robot held low for a second has fallen, even if it has not tipped over | Accepted | A2 |
| [0034](0034-the-robot-takes-the-grounds-contact-softness.md) | The robot takes the ground's contact softness, on any MuJoCo from 3.3.6 | Accepted | A2 |
| [0035](0035-an-alarm-interrupts-the-mission-in-progress.md) | An alarm becomes a mission that interrupts the one in progress, between two steps | Accepted, amended by 0040 | A2 |
| [0036](0036-a-leg-knows-the-edges-of-the-ground.md) | A leg knows the edges of the ground, and a robot profile says the highest one its walking takes | Accepted | A2 |
| [0037](0037-the-ground-stops-a-foot-within-a-physics-step.md) | The ground stops a foot within a physics step, and the Go2's approach asks for no speed its policies stand at | Accepted | A2 |
| [0038](0038-a-shift-runs-through-the-mcp-server.md) | A shift is checked and run through the MCP server, on files held to the working folder | Accepted | A2 |
| [0039](0039-the-curb-stays-the-go2s-limit-with-its-cause.md) | The 10 cm curb stays the Go2's stated limit, with its cause: a hind shin caught on the curb's edge | Accepted | A2 |
| [0040](0040-a-shift-takes-events-from-a-program.md) | A shift takes events from a program while it runs, at the pace of the wall clock | Accepted, amended by 0041 | A2 |
| [0041](0041-in-real-time-the-simulator-keeps-the-wall-clocks-pace.md) | In real time the simulator keeps the wall clock's pace | Accepted | A2 |

Proposed, to be accepted before the first robot (M4.1): 0013 (locomotion on the robot) and 0014 (where the runtime runs), written in M4.0, the prerequisites milestone that needs no robot. 0015 replaced the simulator half of 0013: the simulator can now walk the robots with learned policies on outdoor ground, while the robot itself will still walk with the vendor's controller. Q14 of the spec (perception on the real robot) is answered in simulation by 0016: `navigate` corrects its drifting pose with AprilTags at known places, read by `MarkerPerceiver`; the drift figures and the tag plan are to be checked with the first lab results. Multi-robot missions (a dog scouting for a humanoid) are out of scope for v0 and would need their own ADR after M4 (see 0012).

New ADRs start from [template.md](template.md).
