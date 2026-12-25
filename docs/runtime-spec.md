# Physical Agent Runtime: Specification v0.1

Status: v0.1, M0 to M3 implemented · Date: 2026-10-01, aligned with the code on 2026-10-04

Parts that are specified but not built yet are marked *(not implemented yet)*.

> A minimal runtime that turns a legged robot (a humanoid like the Unitree G1, or a quadruped like the Go2 for support tasks) into a **reliable executor of simple physical tasks**, programmable by an AI agent but never directly controlled by it. Designed to be developed and tested entirely in simulation before touching the robot.

---

## 0. Principles (non-negotiable)

| # | Principle | What it means in practice |
|---|-----------|---------------------------|
| P1 | **KISS** | No robotics framework in the core. Pure Python, few abstractions, each with a reason. If something can be done with a function, it is not done with a class. |
| P2 | **Sim-first** | Every feature is born and passes its tests in MuJoCo before running on the robot. The real robot is an adapter like any other. |
| P3 | **Testable without hardware** | Every component has a test that runs in CI without a GPU and without a robot. Real adapters are the only components that cannot be tested in CI, and they are as thin as possible. |
| P4 | **The LLM proposes, the runtime disposes** | The LLM produces a declarative plan made of whitelisted skills with validated parameters. It has no access to joints, speeds, torques. Ever. |
| P5 | **Independent safety layers** | No single software component is the only barrier. Hardware e-stop, watchdog, geofence, speed limits, skill preconditions: each layer works even if the others fail. |
| P6 | **Everything is observable and recorded** | Every execution produces a structured event log and a reproducible episode. What is not in the log did not happen. |
| P7 | **Supervised by default** | The runtime starts in supervised mode (a human can stop everything at any time). Unsupervised autonomy is a feature unlocked per skill, with numerical evidence. |
| P8 | **Thin adapters, thick core** | The logic lives in the core. Adapters only translate. If an adapter contains task logic, it is an architectural bug. |

---

## 1. Scope and non-goals

### 1.1 In scope (v0)

- One robot at a time, described by a **robot profile** (`unitree_g1` humanoid, `unitree_go2` quadruped; ADR-0012). A plan may only use the skills the robot's capabilities allow.
- **Sequential** tasks, composed of whitelisted skills.
- **Shifts** (ADR-0032): one robot stays in its scene for hours and serves the missions a schedule puts in its queue, one plan and one episode each, going back to its dock to charge in between. An event from outside the robot, an alarm, queues a mission too, and a mission of higher priority interrupts the running one between two steps (ADR-0035); the events come from a timeline file, so that a simulated shift can be run again, or from a program while the shift runs, at the pace of the wall clock (ADR-0040). One robot, one queue: not a fleet.
- **Known and mapped** environment: named locations, known objects (markers or predefined classes).
- Two targets: `SimAdapter` (MuJoCo; kinematic or walking with learned policies, indoors or on outdoor ground) and `UnitreeG1Adapter` *(not implemented yet, M4)*. A third adapter, `FakeAdapter`, is in-memory and serves unit tests.
- v0 skills: `navigate`, `detect`, `inspect`, `pick`, `place`, `wait_for_human`, `say`.
- Optional LLM Planner: recurring tasks use static YAML plans.
- Minimal operator console: live status, stop, answers to operator requests (`retry`, `skip`, `abort`, `continue`).

### 1.2 Non-goals (v0)

- Multi-robot, fleet coordination.
- Reinforcement Learning *inside* the runtime. Trained policies (locomotion, grasp) are consumed as black boxes behind a skill or an adapter.
- ROS2 in the core. A `Ros2BridgeAdapter` may exist, but it is optional and not a dependency.
- Navigation in unknown environments (live SLAM). v0 uses prebuilt maps.
- Conversational voice interaction. `say` is a feedback primitive, not a dialogue.
- Contact-rich manipulation (doors, buttons, insertions). Arrives in v1+ as separate skills.

---

## 2. Architecture

```
┌────────────────────────────────────────────────────────────────────────┐
│  Interfaces           CLI · chat · webhook · operator console           │
└───────────────┬────────────────────────────────────────────────────────┘
                │ natural-language request  or  TaskPlan YAML
                ▼
┌────────────────────────┐        ┌────────────────────────────────────┐
│  Planner               │        │  Skill Registry (whitelist)        │
│  LLM structured output │◄───────│  parameter schema for each skill   │
│  or StaticPlanner      │        └────────────────────────────────────┘
└───────────────┬────────┘
                │ TaskPlan (validated, JSON)
                ▼
┌────────────────────────────────────────────────────────────────────────┐
│  Task Executor                                                          │
│  step → precondition → execute(skill) → postcondition → next / recover  │
└───────┬────────────────────────┬──────────────────────┬────────────────┘
        │                        │                      │
        ▼                        ▼                      ▼
┌───────────────┐   ┌─────────────────────┐   ┌──────────────────────────┐
│  World State  │   │  Skills             │   │  Safety Monitor          │
│  locations    │   │  navigate · detect  │   │  watchdog · geofence     │
│  objects      │   │  pick · place       │   │  speed cap · e-stop      │
│  robot pose   │   │  inspect · wait     │   │  (can stop everything)   │
│  battery      │   └──────────┬──────────┘   └──────────────────────────┘
└───────────────┘              │
        ▲                      ▼
        │           ┌─────────────────────┐   ┌──────────────────────────┐
        │           │  Perceiver          │   │  Event Log / Recorder    │
        └───────────│  ground truth (sim) │   │  JSONL + frames + state  │
                    │  markers, VLM later │   │  → replay, dataset       │
                    └──────────┬──────────┘   └──────────────────────────┘
                               │
                               ▼
                    ┌─────────────────────┐
                    │  RobotAdapter port  │
                    └──┬──────────────┬───┘
                       │              │
             ┌─────────▼───┐   ┌──────▼──────────────┐
             │ SimAdapter  │   │ UnitreeG1Adapter    │
             │ MuJoCo      │   │ unitree_sdk2_python │
             └─────────────┘   └─────────────────────┘
```

Implemented today: the CLI and the terminal operator console as interfaces, `StaticPlanner` and `LLMPlanner`, the Executor, seven skills, the Safety Monitor, `FakePerceiver` and `SimPerceiver` (ground truth from the scene), the event log and episode writer, `FakeAdapter` and `SimAdapter`. Not implemented yet: chat and webhook interfaces, marker and detector perception, the VLM, `UnitreeG1Adapter`.

### 2.1 Responsibilities

| Component | Does | Does not |
|-----------|------|----------|
| **Planner** | Turns a request into a valid `TaskPlan`. | Does not execute anything. Does not know the hardware. |
| **Task Executor** | Runs the plan's steps one at a time, handles retries and escalation. | Does not decide *what* to do. Does not move the robot directly. |
| **Skill** | Performs an atomic action with verifiable preconditions and postconditions. | Does not call other skills. Does not talk to the LLM. |
| **World State** | Single source of truth about locations, objects, robot. | Is not a database. It is a serializable in-memory object. |
| **Perceiver** | Answers "what do you see?" and "where is X?". | Does not decide what to do with what it sees. |
| **Safety Monitor** | Watches telemetry and state; can stop the robot independently of the Executor. | Does not plan. Does not recover. It just stops. |
| **RobotAdapter** | Translates abstract commands into SDK/sim calls and sensor readings into common structures. | No task logic. No retries. |
| **Event Log / Recorder** | Records everything, append-only. | Does not interpret. |
| **Operator Console** | Shows the run as it happens, stops the robot (Ctrl+C), answers operator requests with one of the offered options. | Is not a teleoperation app (v0). |

### 2.2 Why no ROS2 in the core

ROS2 solves problems we do not have in v0: many processes, many languages, many distributed nodes. The cost is high: setup, build system, DDS, difficulty of unit testing. The core stays pure Python with `asyncio`. If a ROS2 node is ever needed (e.g. for Nav2 or for a driver), it lives in an adapter or in a separate process with a narrow interface. This decision is recorded as ADR-0001.

---

## 3. Core contracts

All types are `pydantic.BaseModel` (validation and JSON serialization for free). The code below is normative for the signatures and indicative for the implementation; the source of truth is `runtime/spingi/core/`.

### 3.1 Base types

```python
NAME_PATTERN = r"^[A-Za-z0-9_-]{1,64}$"   # names of locations, objects and classes

class Strict(BaseModel):                  # allow_inf_nan=False: NaN and infinity are rejected
    ...

class Pose2D(Strict):
    x: float
    y: float
    yaw: float = 0.0    # rad

class Pose3D(Strict):
    x: float; y: float; z: float
    qx: float = 0.0; qy: float = 0.0; qz: float = 0.0; qw: float = 1.0

class Location(Strict):
    name: str           # "shelf_A", "workstation_B"; matches NAME_PATTERN
    pose: Pose2D
    tolerance_m: float = 0.15           # > 0

class ObjectRef(Strict):
    id: str             # "red_box_01"; matches NAME_PATTERN
    cls: str            # "red_box"; matches NAME_PATTERN
    pose: Pose3D | None = None
    confidence: float = 0.0             # 0..1
    marker_id: int | None = None   # its AprilTag, read by MarkerPerceiver

class Landmark(Strict):                 # an AprilTag at a known place, to correct the robot's pose (ADR-0016)
    marker_id: int
    pose: Pose2D        # the tag's centre on the ground plane; yaw: the direction its face looks
    height_m: float = 0.6               # of the tag's centre above the ground, 0 < h <= 3
    size_m: float = 0.2                 # side of the black square, 0 < s <= 0.6
```

Names travel into the simulator's XML, the planner's prompt and the terminal, so they share one conservative alphabet. Geometry never accepts NaN or infinity: a NaN setpoint is rejected by validation instead of reaching a motor.

### 3.2 World State

```python
class RobotState(Strict):
    pose: Pose2D
    battery_pct: float = 100.0
    holding: ObjectRef | None = None
    mode: Literal["idle", "walking", "manipulating", "estop"] = "idle"

class WorldState(BaseModel):
    locations: dict[str, Location] = {}
    objects: dict[str, ObjectRef] = {}
    landmarks: list[Landmark] = []      # part of the map, like the locations: never changed by a skill
    robot: RobotState
    ts: float = 0.0

class StateDelta(Strict):              # what a skill proposes; applied by the Executor
    robot_pose: Pose2D | None = None
    robot_mode: RobotMode | None = None
    battery_pct: float | None = None
    holding: ObjectRef | None = None
    clear_holding: bool = False
    objects_upsert: dict[str, ObjectRef] = {}
    objects_remove: list[str] = []
    ts: float | None = None
```

Rules:
- The state is updated **only** by the Executor, with `apply_delta(state, delta)` (pure: it returns a new state), after a skill succeeds and its postconditions pass on the candidate state. No skill modifies the state directly: it returns a `StateDelta`. Perception results enter the state the same way: `detect` and `inspect` put the objects they see in `objects_upsert`.
- It is JSON-serializable at any time. The simplest test in the world: `WorldState.model_validate(state.model_dump())`.
- The initial state of a run comes from the scene file (`spingi.scenes.load_world`).

### 3.3 Skill

```python
class SkillOutcome(StrEnum):
    SUCCESS = "success"
    RECOVERABLE = "recoverable"   # retry, possibly with different parameters
    NEEDS_HUMAN = "needs_human"   # stop and ask
    FATAL = "fatal"               # stop everything, do not retry

class SkillResult(BaseModel):
    outcome: SkillOutcome
    delta: StateDelta | None = None
    reason: str = ""
    evidence: dict[str, Any] = {}   # e.g. {"frame_id": "...", "objects": [...]}; later steps can reference it

class Check(BaseModel):
    ok: bool
    reason: str = ""

class SkillContext(BaseModel):
    state: WorldState
    robot: RobotAdapter
    perceiver: Perceiver
    log: EventLog
    human: HumanGateway | None = None   # used by wait_for_human
    deadline_s: float

class SkillParams(BaseModel):           # base of every Params: extra="forbid", an unknown key is an error
    ...

class Skill:                            # base class
    name: ClassVar[str]
    Params: ClassVar[type[SkillParams]] # parameter schema, also what the planner sees
    default_deadline_s: ClassVar[float] = 30.0

    @classmethod
    def location_params(cls) -> list[str]: ...  # the Params fields typed LocationName / LocationNames

    def preconditions(self, params, state: WorldState) -> Check: ...
    async def execute(self, params, ctx: SkillContext) -> SkillResult: ...
    def postconditions(self, params, state: WorldState) -> Check: ...
    async def abort(self) -> None: ...
```

The `SkillRegistry` is the whitelist: `default_registry()` registers the seven v0 skills, `names()` lists them and `schemas()` returns the JSON schema of each `Params`. `register` refuses a skill whose `Params` would accept a key it does not declare, so every skill's parameters are strict (ADR-0026).

A parameter that names a location of the scene is typed `LocationName` (one name) or `LocationNames` (a list), from `spingi.core.skill`: `navigate.to`, `navigate.via`, `inspect.target`, `place.at`. The type is `str` or `list[str]` with a marker that `validate_plan` reads and the JSON schema leaves out (ADR-0025).

Rules:
- `preconditions` and `postconditions` are **pure**: they read the state and do not touch the robot. Testable with a hand-built `WorldState`.
- `execute` is the only place where `RobotAdapter` and `Perceiver` are called.
- Every skill has a `default_deadline_s`, in robot time; a step can override it with `deadline_s`. When it expires the Executor calls `abort()`, stops the robot and the result is `RECOVERABLE`, never silence. An exception raised by a skill stops the robot and becomes `NEEDS_HUMAN`, except `RobotEstopped`, which is `FATAL`.
- A skill does not call another skill. Composition lives in the plan.

#### v0 skills

| Skill | Parameters | Precondition | Postcondition |
|-------|------------|--------------|---------------|
| `navigate` | `to: LocationName`, `via: LocationNames = []` (waypoints, in order), `max_speed: float = 0.5` (m/s, 0 < v ≤ 2) | `to` and every `via` location exist, battery ≥ 10 %, robot not in `estop` | robot within `tolerance_m` of `to`. Each leg is a straight line; evidence `reached`, `path`, `distance_m`. Before leaving and at every waypoint it looks for the landmarks in view and corrects its pose with the first one seen (`robot.relocalized`; `localization.missed` when one was expected and not seen), walking the difference when the correction moves it off the waypoint; a retry resumes from the waypoint the robot stands at (ADR-0016) |
| `detect` | `cls: str`, `expect: int = 1` | robot mode `idle` | at least `expect` objects of class `cls` seen (checked in `execute`, `RECOVERABLE` otherwise); they enter `objects` with their pose; evidence `objects`, `frame_id` |
| `inspect` | `target: LocationName`, `checks: list[str] = []` | `target` is a known location, robot within its tolerance, not in `estop` | evidence contains `frame_id`, a result per check and the list of `anomalies`. `present:<cls>` and `absent:<cls>` are evaluated with the Perceiver; any other check is recorded as not evaluated. An anomaly does not fail the skill |
| `pick` | `object_id: str`, `arm: "left" \| "right" = "right"` | hand empty, object with known pose within 0.9 m of the base | `robot.holding.id == object_id`; the object leaves `objects` |
| `place` | `at: LocationName`, `arm = "right"`, `height_m: float = 0.9` | `robot.holding` not null, robot within the tolerance of `at` | `robot.holding is None`; the object is back in `objects` with the pose where it was put down |
| `wait_for_human` | `prompt: str`, `timeout_s: float = 300` (≤ 3600) | – | the robot is stopped and the operator answered `continue`. `abort` or no answer within `timeout_s` gives `RECOVERABLE` |
| `say` | `text: str` (1 to 200 characters) | – | always `SUCCESS`; the text is in a `say` event |

### 3.4 Task Plan

```yaml
# plans/demo_material_runner.yaml (abridged)
id: demo_material_runner
description: "Fetch the red box from shelf A and deliver it to workstation B"
deadline_s: 600
steps:
  - skill: navigate
    params: { to: shelf_A, via: [aisle_in] }
    on_failure: { retry: 2, then: needs_human }
  - skill: detect
    params: { cls: red_box, expect: 1 }
    on_failure: { retry: 2, then: needs_human }
  - skill: pick
    params: { object_id: "$detect.objects[0].id" }   # reference to the evidence of a previous step
    on_failure: { retry: 1, then: needs_human }
  - skill: navigate
    params: { to: workstation_B, via: [aisle_out] }
  - skill: place
    params: { at: workstation_B }
  - skill: say
    params: { text: "Delivery completed" }
```

```python
# OnFailure, Step and TaskPlan have extra="forbid": a key they do not declare is an error
class OnFailure(BaseModel):
    retry: int = Field(0, ge=0, le=10)
    then: Literal["needs_human", "abort", "skip"] = "needs_human"

class Step(BaseModel):
    skill: str
    params: dict[str, Any] = {}
    on_failure: OnFailure = OnFailure()
    deadline_s: float | None = None     # overrides the skill's default_deadline_s

class TaskPlan(BaseModel):
    id: str                             # [A-Za-z0-9_-]{1,64}
    description: str = ""
    steps: list[Step]                   # at least one
    deadline_s: float | None = None     # time budget of the whole run, in robot time
```

Rules:
- The plan is validated **before** it starts (`validate_plan`): every `skill` exists in the registry, every `params` passes the skill's schema, every reference points to a previous step, and every location a step names is a location of the scene (ADR-0025). An invalid plan never moves the robot.
- **A location the scene does not have is an error**, with the closest known name when there is one, ignoring case: `step 0 (navigate): unknown location 'pump_a', did you mean 'pump_A'?`. The Executor passes the scene's locations (`state.locations`) and the LLM planner the locations of the world it showed the model. A location parameter whose whole value is a reference is resolved at run time and not checked; the skill's precondition checks what it resolves to.
- **An unknown key is an error, never a default** (ADR-0026). A misspelled parameter fails the skill's schema: `max_sped: 0.8` on `navigate` gives `step 0 (navigate): invalid parameters: max_sped: Extra inputs are not permitted` and the run ends as `invalid_plan`, instead of walking at the default 0.5 m/s. A misspelled key of the plan itself (`on_failre`, `retires`, `dealine_s`) fails `TaskPlan` when the file is loaded: `load_plan` raises `PlanError` with one line per error, `invalid plan (<path>): steps.0.on_failre: Extra inputs are not permitted`.
- A reference has the form `$<step>.<path>`: `<step>` is either a skill name (the nearest previous step with that skill) or a step index; `<path>` walks the step's evidence with dict keys and `[i]` list indexes only (no attributes; a name starting with `_` is refused), for example `$detect.objects[0].id` or `$2.objects[0].id`. A reference is always the **whole value** of a parameter, never a substring: `"text": "$navigate.reached"` is valid, `"text": "arrived at $navigate.reached"` is not (it is a plain string). References are resolved just before the step runs; a reference that cannot be resolved is a step failure handled by `on_failure.then`.
- The plan is data. It is versioned, diffed, tested.
- No control flow beyond `on_failure`. No `if`, no loops (v0). If they are needed, the Planner generates a different plan.

### 3.5 Robot Adapter

```python
class RobotAdapter(Protocol):
    # Locomotion (high-level: the locomotion controller belongs to the vendor)
    async def walk_to(self, pose: Pose2D, max_speed: float) -> None: ...
    async def stop(self) -> None: ...
    async def get_pose(self) -> Pose2D: ...             # the robot's own estimate: it drifts (ADR-0016)
    async def relocalize(self, pose: Pose2D) -> None: ...  # correct the estimate with a pose measured from outside

    # Manipulation (v0: target positions, no torque)
    async def move_arm(self, arm: Literal["left","right"], target: Pose3D, duration_s: float) -> None: ...
    async def gripper(self, arm: Literal["left","right"], action: Literal["open","close"]) -> GripResult: ...

    # Sensors
    async def get_camera(self, name: str = "head") -> Frame: ...
    async def get_joint_state(self) -> JointState: ...
    async def get_battery(self) -> float: ...

    # Safety
    async def estop(self) -> None: ...        # irreversible until manual reset
    async def heartbeat(self) -> None: ...    # feeds the watchdog; if heartbeats stop, the robot stops
    def set_speed_limit(self, max_speed: float) -> float: ...  # never raises the limit; returns the one in force

    clock: Clock                              # the robot's time (below)
    estopped: bool                            # True from estop() until a manual reset; terminal for the Executor
    capabilities: frozenset[Capability]       # what the robot has: locomotion, camera, arm (ADR-0012)

class RobotEstopped(RuntimeError): ...        # raised by any motion command while the e-stop is engaged
class RobotFell(RobotEstopped): ...           # the robot is down: an e-stop that also says where it fell
class CapabilityMissing(RuntimeError): ...    # raised by a command for a part the robot does not have (an arm on a Go2)

class GripResult(BaseModel):                  # what the gripper reports; skills check it instead of trusting the command
    holding: bool
    object_id: str | None = None              # which object is held, when the adapter can tell
    released_at: Pose3D | None = None         # where a released object ended up, if known

class Clock(Protocol):                        # robot time
    def now(self) -> float: ...
    async def sleep(self, seconds: float) -> None: ...

class Frame(BaseModel):                       # an image reference, never the bytes
    id: str; ts: float; camera: str = "head"
    width: int = 0; height: int = 0
    data_ref: str | None = None               # path of the image the adapter wrote, if any
```

**Robot time** (ADR-0011). Everything that paces itself on the robot uses the adapter's `clock`: the Safety Monitor's period, the watchdog, step deadlines and the plan budget. On a real robot and in `FakeAdapter` it is the wall clock (`WallClock` in `core/clock.py`, monotonic); in `SimAdapter` it is simulated time (`SimClock`), whose `sleep` returns once the simulation has advanced by that much and costs nothing while the robot is idle. A simulation run as fast as possible is therefore checked as often, in robot time, as the real robot would be. In real time (`--realtime`, `--view`, a shift that listens) the simulator keeps that time at the wall clock's pace: a step sleeps what its computing left of it, recovers up to half a second, and gives up what is further behind (ADR-0041).

Rules:
- Every call has a timeout. An adapter that blocks forever is a bug. *(Not enforced inside the adapters yet: the Executor's per-skill deadline bounds every call made from a skill, in robot time and in wall-clock time; the session bounds `stop` and `estop` at 2 s.)*
- `walk_to` accepts `max_speed` and **cannot** exceed the limit set by the Safety Monitor through `set_speed_limit`, which can only lower it. The adapter clamps to its `speed_cap`, always, and records `last_applied_speed`.
- Every motion command (`walk_to`, `move_arm`, `gripper`) checks the e-stop and the watchdog before it acts: an engaged e-stop raises `RobotEstopped`, a stale heartbeat raises `WatchdogExpired`. During a walk and its final turn `SimAdapter` keeps checking the watchdog at every tick and stops the robot when it lapses; its `move_arm` checks both at every tick.
- After `estop`, `estopped` is `True` and every motion command raises `RobotEstopped` until a manual reset (`reset_estop()`, not reachable from the runtime).
- A collision stops the robot where it is, while walking and while turning in place (`SimAdapter` records `blocked_by`). With physics locomotion (ADR-0015) a collision is a real contact: pushing an obstacle with more than 40 N for 0.1 s stops the walk, a brush does not; a walk that makes no progress for 4 s stops with `blocked_by: stuck`.
- A robot that falls is e-stopped by its adapter, which raises `RobotFell` with where it happened, from that command and every later one, until people pick it up and reset it. The Executor records `robot.fell` and ends the run as `estop`. `SimAdapter` detects it in physics mode (the base tilted more than 60 degrees, or lower than the walking policy's fall height, or under its down height for a second: down without tipping over, ADR-0033); the hardware adapter will take it from the vendor's state.
- `estop` has no preconditions and cannot fail silently. If the SDK does not respond, the adapter logs it as `FATAL` *(applies to the hardware adapter, M4.1)*.
- On hardware the robot's own command timeout (the SDK's or the controller's) is configured by the adapter at connection time, shorter than the session watchdog, and the adapter refuses to start if it cannot set it: the in-process watchdog protects against a stuck control loop, the hardware timeout against a frozen or dead process. The contract suite checks that the adapter reports the timeout it set.
- `capabilities` says which parts the robot really has. Each skill declares what it `requires` (`navigate`: `locomotion`; `detect`, `inspect`: `camera`; `pick`, `place`: `arm`); `validate_plan` rejects a plan that needs more than the robot has, so it ends as `invalid_plan` before anything moves, and the LLM planner is built from `registry.subset(capabilities)`. The robot's name, model and capabilities come from a `RobotProfile` in `spingi/robots.py` (ADR-0012), never from code paths per robot.
- Three implementations: `FakeAdapter` (in-memory, instantaneous, for unit tests), `SimAdapter` (MuJoCo; loads the G1 or the Go2 from the profile; a kinematic base by default, ADR-0006, or walking with learned policies on the scene's ground, `locomotion="physics"`, ADR-0015), `UnitreeG1Adapter` *(not implemented yet, M4; the Go2 shares the SDK, so one adapter parametrized by profile is the plan)*.
- `get_pose` is the robot's estimate, not the truth: odometry drifts by a few per cent of the distance walked. `relocalize(pose)` corrects it with a pose measured from outside (a landmark); from then on `get_pose`, the targets of `walk_to` and the camera pose written in a `Frame` are in the corrected frame. `SimAdapter` keeps the estimate as an offset from the true pose: exact by default; with `odometry="drift"` (physics only) the offset changes at every tick with per-run scale errors, a gyroscope bias and random error that grows with the distance walked and the turns, worse on gravel and dirt, and the start jitter is unknown to the robot. The hardware adapter keeps the same offset over the robot's odometry (ADR-0016). With `camera_noise` the head camera's frames are blurred, noisy, JPEG-compressed and written as `.jpg`, and the camera model's focal length is about 1 % off. `SimAdapter` records the end of every walk as `sim.arrival` in the event log (target, true and believed pose, the gap): ground truth for the gate, never read by the runtime.
- In physics mode `walk_to` is a closed loop on the measured pose that streams velocity commands to the walking controller (`follow` in `adapters/sim_mujoco/locomotion.py`): turn towards the waypoint if it is behind, walk while steering, sidestep the last centimetres, turn to the final heading; commands ramp at 1 m/s² and 2.5 rad/s². It arrives within about 6 cm and 0.08 rad, then stands for 0.3 s. The hardware adapter will run the same loop above the vendor's controller.

### 3.6 Perceiver

```python
class Perceiver(Protocol):
    async def detect(self, frame: Frame, cls: str) -> list[ObjectRef]: ...
    async def localize(self, frame: Frame, marker_id: int) -> Pose3D | None: ...
```

Positions come out in the frame the camera's pose was given in, the robot's estimate: if the estimate has drifted, so has what it sees. `localize` returns a marker's centre and, as a rotation about the vertical, the direction its face looks: what `navigate` needs to correct the robot's pose with a landmark (ADR-0016).

Implemented: `FakePerceiver` (configured objects, optional false-negative rate; on the fake adapter only those in the head camera's view, as `SimPerceiver`), `SimPerceiver`, which reads the ground truth from the scene with configurable noise to test the logic without models (section 6), and `MarkerPerceiver`, which reads AprilTags on objects and landmarks from the images. Planned: a fixed-class detector (YOLO on known classes) *(not implemented yet)*; v1: VLM as another `Perceiver` behind the same interface.

### 3.7 Human gateway

```python
OperatorAction = Literal["retry", "skip", "abort", "continue"]

class HumanRequest(BaseModel):
    run_id: str
    step_index: int
    skill: str
    reason: str
    options: list[OperatorAction] = ["retry", "skip", "abort"]

class HumanResponse(BaseModel):
    action: OperatorAction
    note: str = ""

class HumanGateway(Protocol):
    async def ask(self, request: HumanRequest, timeout_s: float) -> HumanResponse: ...
```

Rules:
- The answer is one of the request's `options`, no free-form input. A failed step offers `retry`, `skip`, `abort`; `wait_for_human` offers `continue`, `abort`.
- Implementations: `ScriptedHuman` (fixed answers, for tests, `--operator auto` and `spingi bench`) and the terminal `ConsoleHuman` (ADR-0008).

### 3.8 Events

Every event is a JSONL line. `ts` is wall-clock time; when the adapter has a simulated clock, every event also carries `sim_t` (simulated seconds).

```json
{"ts": 1791073605.255797, "run_id": "r-20261004-022645-bc34e6", "kind": "safety.speed_capped", "sim_t": 0.0, "limit": 0.8, "applied": 0.8}
{"ts": 1791073605.256748, "run_id": "r-20261004-022645-bc34e6", "kind": "step.start", "sim_t": 0.0, "index": 1, "skill": "navigate", "params": {"to": "shelf_A"}}
{"ts": 1791073605.256799, "run_id": "r-20261004-022645-bc34e6", "kind": "skill.start", "sim_t": 0.0, "skill": "navigate", "attempt": 0}
{"ts": 1791073605.271581, "run_id": "r-20261004-022645-bc34e6", "kind": "skill.end", "sim_t": 4.02, "skill": "navigate", "attempt": 0, "outcome": "success", "reason": "", "duration_s": 0.0147}
```

Event kinds (v0):
- run and plan: `run.start`, `run.end`, `plan.validated`, `plan.invalid`;
- steps: `step.start`, `step.end`, `step.retry`, `step.skip`, `step.abort`;
- skills: `skill.start`, `skill.end`, `skill.precondition_failed`, `skill.postcondition_failed`, `skill.deadline`, `skill.exception`, `state.delta`, `perception.result`, `say`, `adapter.call`;
- safety: `safety.armed`, `safety.disarmed`, `safety.speed_capped` (`limit` from the scene, `applied` the cap now in force on the adapter), `safety.geofence`, `safety.battery_low`, `safety.estop` (a `FATAL` outcome), `safety.monitor_error` (a check raised; the robot was e-stopped);
- robot: `robot.fell` (`skill`, `reason` with where it fell; the run ends as `estop`);
- operator: `human.request`, `human.response`, `human.timeout`, `operator.stop`.

`adapter.error` *(not implemented yet)*.

Rules of the `EventLog`: `ts`, `run_id` and `kind` are reserved and an event whose data uses them is rejected (`ValueError`). Subscribers (the console, a future UI) are observers: one that raises is removed, its error is recorded in `subscriber_errors`, and the run goes on.

Besides the events, the episode holds the camera frames taken by skills and the robot and object trajectory (`docs/episode-format.md`). Periodic `WorldState` snapshots *(not implemented yet)*: the state can be rebuilt from the scene and the `state.delta` events. A recorded run is a reproducible **episode** and, in the longer term, a dataset sample for imitation learning.

---

## 4. Execution model

```
errors = validate_plan(plan, registry, robot.capabilities, state.locations)
if errors → plan.invalid, run.end(status=invalid_plan); nothing moves

for index, step in plan.steps:
    if robot.estopped → finish(estop)
    if plan.deadline_s and elapsed (robot time) > plan.deadline_s → finish(deadline)
    if stop_between_steps and (reason = stop_between_steps()) → finish(aborted, reason)
    params = resolve_references(step.params, outputs) → validate against skill.Params
        (failure → escalate(step, reason) according to on_failure.then)

    attempt = 0; operator_retries = 0
    loop:
        yield to the event loop                          # signal handlers and the safety monitor run here
        check = skill.preconditions(params, state)
        if not check.ok:
            result = NEEDS_HUMAN("precondition: " + check.reason)   # no retries: nothing changed since the check
        else:
            deadline = min(step.deadline_s or skill.default_deadline_s, plan budget left)
            result = await run_with_deadline(skill.execute, ctx, deadline)
                # deadline (robot time, or the same amount of wall-clock time) → skill.abort(), robot.stop(), RECOVERABLE
                # RobotEstopped → FATAL
                # other exception → robot.stop(), NEEDS_HUMAN
            if robot.estopped → finish(estop)
            if the plan budget cut this deadline and it expired → finish(deadline)
            if result.outcome == SUCCESS:
                candidate = apply_delta(state, result.delta)
                if skill.postconditions(params, candidate).ok:
                    state = candidate; outputs.append(result.evidence); next step
                result = RECOVERABLE("postcondition: " + reason)
        if result.outcome == FATAL: estop(); finish(estop)
        if result.outcome == RECOVERABLE and attempt < step.on_failure.retry:
            attempt += 1; continue
        decision = escalate(step, result.reason)        # needs_human / abort / skip according to on_failure.then
        retry → operator_retries += 1; if operator_retries > MAX_OPERATOR_RETRIES → finish(aborted)
                attempt = 0; continue
        skip  → outputs.append({}); next step
        abort → finish(aborted)
finish(success)
```

Rules:
- **One skill at a time.** No parallelism between skills in v0. The parallelism that is needed (safety monitor, console) runs in separate `asyncio` tasks that do not move the robot. The Executor yields to the event loop before every attempt.
- **Precondition idempotence**: every attempt re-checks the preconditions. If the object has disappeared in the meantime, we do not retry blindly. A failed precondition goes straight to the step's escalation policy (`on_failure.then`) without consuming retries, because nothing has changed since the check; an operator's `retry` checks it again.
- **Retries** apply to `RECOVERABLE` only. `NEEDS_HUMAN` goes straight to escalation.
- **Escalation** follows `on_failure.then`. `skip` and `abort` act without asking (`step.skip`, `step.abort` events). `needs_human` stops the robot, emits `human.request` and waits for the operator with a timeout (300 s by default); no answer means `abort` (`human.timeout`). The operator's answer is one of `retry`, `skip`, `abort`; no other free-form input. `retry` resets the step's retry budget, at most `MAX_OPERATOR_RETRIES` = 3 times per step; the fourth `retry` aborts the run.
- **Deadlines run on robot time.** A step's deadline races the robot clock (simulated time in fast simulation) and the same amount of wall-clock time, a guard against a skill or adapter that hangs without the robot's clock moving; the first to expire ends the attempt.
- **Time budget per run**: a plan may declare a total `deadline_s` in addition to the per-skill deadline. It is robot time (the session gives the Executor the adapter's clock). It is checked before each step and also enforced inside a step: the step's deadline is cut to what is left of the budget, and when that cut deadline expires the run ends with status `deadline`.
- **E-stop is terminal** (ADR-0011). The Executor checks `robot.estopped` before each step and after each skill; an e-stopped robot (by the Safety Monitor, the operator or the adapter) ends the run with status `estop` and no retry or operator request is offered. A `RobotEstopped` raised inside a skill is `FATAL`, and a `FATAL` outcome e-stops the robot (act first, then `safety.estop`) and ends the run with status `estop`.
- **Asked to stop between two steps** (ADR-0035). Whoever starts a run may give the Executor a question, `stop_between_steps`, asked once before each step, after the e-stop and the budget and never between two attempts of a step: a reason for an answer ends the run as `aborted` with that reason. The Executor does not know who asks or why; a shift answers `preempted` when a more urgent mission waits.
- **Run status**: `success`, `aborted`, `invalid_plan`, `deadline`, `estop` or `error`, in the `run.end` event and in `RunResult`. `error` is set by the session when the run itself raised. Every run that does not succeed ends with `robot.stop()`, unless the robot is already e-stopped.
- **Session** (`session.py`): the Safety Monitor is armed (heartbeat, speed cap) before the Executor starts. Any exception from the run ends it with status `error`; then the robot is stopped (2 s timeout), the SIGINT handler removed, the monitor stopped and the adapter closed, each cleanup step independent of the others, and the episode is still written, from what the adapter's `recording()` returns (ADR-0023). Settings that contradict each other are refused when the `SessionConfig` is built, before anything is loaded.
- **Operator stop**: Ctrl+C during `spingi run` emits `operator.stop`, e-stops the robot (2 s timeout), cancels the run (`run.end` with status `aborted`, reason `operator stop`) and still writes the episode. The first Ctrl+C restores the default handler, so a second Ctrl+C kills the process even if the e-stop hangs.

---

## 5. Layered safety

| Layer | Where it lives | What it does | Independent of |
|-------|----------------|--------------|----------------|
| S0 | Hardware | Physical e-stop button / vendor remote control | all software |
| S1 | Adapter | Watchdog on robot time: every motion command refuses to start (`WatchdogExpired`) when the last `heartbeat` is older than `watchdog_ms`, and `SimAdapter` stops a walk or a turn in progress when it lapses. The heartbeat is sent by the Safety Monitor at every check. Enabled in every session (`spingi run`, `bench`, `replay`) at 500 ms | Executor, Planner |
| S2 | Safety Monitor (separate `asyncio` task) | Geofence (axis-aligned working rectangle) → `estop()` by default (latched, needs a manual reset), or a plain `stop()` at every check with `estop_on_geofence: false`; battery below `min_battery_pct` → `stop()`; speed cap applied with `set_speed_limit` when the monitor starts. Each violation is recorded once per occurrence, after the robot has been stopped (act first, then log). A check that raises e-stops the robot and emits `safety.monitor_error`. Checks every 0.1 s of robot time in a session (`period_s` must be > 0, a zero period would busy-loop); in fast simulation the adapter yields every 0.2 s of simulated time, so that is the effective period there. Limits come from the `safety:` section of the scene. Person too close (v1, with depth) *(not implemented yet)* | Executor, Skills |
| S3 | Skill | Preconditions and postconditions; a `FATAL` outcome makes the Executor e-stop the robot | Planner |
| S4 | Planner | Skill whitelist, parameter schema, no access to low-level primitives | – |
| S5 | Operator | Terminal console, Ctrl+C e-stops the robot (`--operator console`). `spingi run` defaults to `--operator auto`, which answers every request with a fixed policy; `spingi plan --run` asks for confirmation, then defaults to the console | – |

A fall is outside the layers above: the adapter e-stops a robot that is down (§3.5), and the gate counts the run as fatal.

Two operating rules:
1. **The LLM is not a safety layer.** It is never asked "is this safe?". The limits are in the runtime.
2. **Every layer has a test that proves it works when the others are broken.** E.g.: a `FakeAdapter` with `watchdog_ms=200` that receives no heartbeat refuses to walk or move the arm (`tests/unit/test_fake_adapter.py`); the watchdog counts simulated time and the monitor's heartbeats keep a long walk alive (`tests/sim/test_robot_time.py`); leaving the geofence e-stops the robot within one check and ends the run with status `estop` even though the plan asks for a target outside it (`tests/sim/test_scenarios.py`); a check that raises e-stops the robot (`tests/unit/test_safety_monitor.py`).

The decisions behind robot time, the terminal e-stop and the latched geofence stop are in [ADR-0011](../adr/0011-robot-time-and-terminal-estop.md); the threat model and how to report a safety or security problem are in [SECURITY.md](../SECURITY.md). Known limit: the watchdog runs in the same process as the heartbeat, so it protects against a stuck control loop, not a frozen interpreter; on the G1 the hardware-side command timeout of the SDK must be the last line *(to be configured in `UnitreeG1Adapter`, M4)*.

---

## 6. Perception v0

Deliberate choice: a **lightly prepared environment** rather than general perception.

- AprilTags at known places (landmarks: on posts and walls) and on standard containers. Reliable localization, zero training. `MarkerPerceiver` (M4.0) reads them from the image a `Frame` refers to, with the camera intrinsics and the camera's world pose that the adapter writes in the frame, and answers `detect` (markers mapped to the scene's objects by `marker_id`) and `localize` (a marker's centre and the direction its face looks). In MuJoCo the objects and the landmarks carry their tag as a texture, so the same code is exercised on rendered frames in CI (`--perception markers`), while `SimPerceiver` (ground truth) stays the default for fast benches.
- Landmarks correct the drifting pose (ADR-0016). A tag is used up to 10 times its side away: farther, its position is still good but the direction its face looks is off by a few degrees, measured on the noisy camera, and that moves the corrected pose by as much again at that distance. A scene is also a tag plan: a tag 2–3 m ahead of every stop, seen at an angle rather than head on from far, two tags either side of a close inspection target, one every 8–10 m on long legs, off the routes. `navigate` averages three frames per look and refuses corrections over 2 m or 0.6 rad as misreads.
- With `camera_noise` the frames carry a real camera's defects: a 0.7 px blur, exposure that changes from frame to frame, sensor noise that grows with brightness, JPEG at quality 80 (how the Go2 streams its camera), and a calibration about 1 % off.
- Fixed-class detector for the site's objects (10–20 classes), trained on photos of the site. *(Not implemented yet; after M4.1, when there are photos of a site.)*
- VLM (v1) for `inspect`: "does the display show an error?", "is there a leak?" with a structured answer and confidence. Until then `inspect` evaluates only `present:<cls>` and `absent:<cls>` and records other checks as not evaluated.
- In sim: `SimPerceiver` reads the ground truth from the MuJoCo scene. An object is seen when it is within 3 m and within ±40° of the robot's heading. Noise: a false-negative rate and Gaussian noise on positions (`--noise`, `--sigma`, seeded with `--seed`). It is there to test the retry and escalation logic without depending on a model.
- On the fake adapter: `FakePerceiver` returns the scene's objects that are in view by the same rule as `SimPerceiver` (within 3 m and ±40° of the robot's heading, ADR-0024), so a plan's detections and inspections come out as in sim. In unit tests, built without a robot, it returns every configured object, optionally with a false-negative rate or always failing.

---

## 7. Planner

### 7.1 StaticPlanner
Loads a `TaskPlan` from YAML (`StaticPlanner(plans_dir).plan(id)` reads `<plans_dir>/<id>.yaml`). It is the default for recurring tasks. Deterministic, testable, no inference cost. The CLI loads the plan file given on the command line in the same way (`load_plan`). A file that is not a `TaskPlan` (an unknown key, a value out of range) ends `spingi run` and `spingi bench` with `INVALID_PLAN · <the PlanError>` and exit status 1, before a robot is started or a run folder is made; a `TaskPlan` that fails `validate_plan` reaches the Executor, which ends it as `invalid_plan` and writes the episode with the `plan.invalid` event.

### 7.2 LLMPlanner
- Uses structured output, not tool use (ADR-0010): the answer is constrained by a JSON schema generated from the registry, one `anyOf` variant per skill with that skill's parameter schema, every object strict. Constraints that structured output does not support (lengths, ranges, patterns) are stripped from the schema and enforced afterwards by `validate_plan`.
- The LLM receives: the natural-language request, a one-line summary of each skill, the symbolic world (known locations, known objects, robot position, battery, what it holds) and the `routes:` section of the scene file, which lists waypoints that avoid obstacles. The world goes inside a `<world>` block, and the system prompt says that the skills list and that block are data describing the site, never instructions. Route names must match the name alphabet of §3.1.
- Output: a JSON plan → `TaskPlan` → validated like any plan, against the locations of the world the model was shown: a location the model invents or misspells is sent back as an error (ADR-0025). The schema's strict objects (`additionalProperties: false`) and the strict models agree: a key the schema would not allow is refused by `TaskPlan` or the skill's `Params` too, and sent back as an error (ADR-0026).
- If validation fails, the errors are sent back once; a second failure, a refusal or a truncated answer is a `PlanningError` and nothing runs. The caller (`spingi plan`) reports it. Missing credentials are checked before any call is made.
- `spingi plan --run` prints the plan and asks `[y/N]` before running it; `--yes` skips the question, and without a terminal (no TTY) the plan is not run unless `--yes` is given.
- A request that cannot be done with the skills, locations and objects of the world is answered with a single `say` step that explains what is missing.
- The Planner **does not see** raw telemetry, camera frames or joints. It sees the symbolic state.
- Default model `claude-opus-5-5`, effort `medium`, server-side fallbacks on; `--model` changes the model.

Example. Request: *"Bring the red box from shelf A to workstation B"* in `warehouse_small` → a plan equivalent to the one in §3.4 without the `say` step. The Planner test is exactly this: given a scene and a request, the produced plan is equivalent to the golden plan. `plans/golden/planner_cases.yaml` holds ten such cases; equivalence means the same skills in the same order and the same parameters with defaults filled in (`say` text, `wait_for_human` prompt and timeout and `on_failure` are not compared; a reference by skill name equals the same reference by index). `spingi eval-planner` runs them and reports the pass rate.

### 7.3 A coding agent as the planner

A coding agent connected through the MCP server (`spingi mcp`, ADR-0030) is a planner of the same kind: it writes a plan, and the scene too, as data; `validate_plan` and the executor decide. It is held to the same boundary as `LLMPlanner` by construction rather than by a schema: the server has no tool that moves the robot outside a plan, reaches only the fake adapter and the simulator, and answers a request for an operator with a fixed policy, never with the model's choice. It needs no API key: the model is the client's.

### 7.4 Shifts: missions on a schedule, and on an alarm

A shift (`spingi shift`, `api.run_shift`, ADR-0032) does not plan: it decides which validated plan runs next and when. A **site** file names the scene, the robot, the dock and the missions, one plan file each, with the triggers that queue them (`every: 15m`). The robot is opened once (`session.open_robot`); each mission is run on it by `session.run_plan`, with its own log, safety monitor and episode, exactly as a run. Missions begin at the location the robot starts at; a robot elsewhere is brought there by a **transit**, a generated one-step `navigate` over the shortest chain of straight legs between locations that clear the obstacles and go over no edge of the ground, the side of a ramp or of a raised area, higher than the robot profile says its walking takes (`spingi.places`, ADR-0036), validated and recorded like any plan. Between missions the robot waits on its dock, charging (`RobotAdapter.wait`); a mission whose expected cost would take the battery under the site's floor waits for the charge. A failed mission does not end the shift; an e-stop, a fall or a robot stranded away from where it must be does, and so does an operator stop (Ctrl+C, a canceled task), also when it lands in a mission.

An **event** (ADR-0035) is something that happens outside the robot: a name, a time and a small mapping (`alarm`, `{ camera: cam_east }`). A trigger of the site waits for it, `{ on: alarm, where: { camera: cam_east }, mission: check_east }`, and the first trigger that matches takes it; an event no trigger waits for is recorded as `unmatched`. In simulation the events of a shift come from a **timeline** file (`--events`, `spingi.timeline`): events written with their time, and events drawn from the shift's seed (so many, in a window of every period, with a value chosen from a list), so a shift is repeatable. While a shift runs they can come from a program instead (ADR-0040): a feed it posts to from any thread (`api.EventFeed`, `spingi.feed`), or one JSON line per event on standard input (`--events -`). An event's time is then the robot's time when it is posted, and the shift runs at the pace of the wall clock: `realtime` on the simulator, the system clock on the in-memory robot. The runtime opens no port, and who may send an event is for the posting program to decide. The shift takes events in where the robot can act on them: between two steps of a mission, and at the end of a wait on the dock, which ends when the next event comes; a shift that listens waits in slices of half a second. Its log tells the queue at every change (`shift.queue`: what runs and what waits, most urgent first), which a live shift prints on the terminal and a program reads.

The queue goes by priority, then by arrival. A mission of higher priority than the running one **interrupts** it between two steps, never inside one: the shift answers the Executor's question (section 4), the episode ends as `aborted` with reason `preempted`, in the format of every episode, and the robot goes to where missions begin by a transit. Priority means the same whatever queued the mission. An interrupted mission of the schedule is not resumed, the next one on the schedule replaces it; an interrupted mission an event queued goes back in the queue and runs again from its start. Transits are one step and are not interrupted; nothing is interrupted once the shift's time is over. A mission stays in the queue until it starts, so a second alarm for a mission still waiting, or waiting for its charge, is answered by the same run. A mission the robot has no way to begin is recorded as `refused`.

The measure of an alarm is the time **from the event to the first look at its place**: the first `inspect` step that succeeds in the mission run for it, counted from the event's own time, with the place it looked at. The report gives the median, the 95th percentile and the largest, and says what became of every event (`answered`, `no_look`, `waiting`, `refused`, `unmatched`) and of every mission. Phase 3 adds live events from a program and the queue on the console. A coding agent checks a site and runs a shift through the MCP server, with the site and every file it names held to the working folder (ADR-0038).

### 7.5 Replanning
v0: no automatic replanning. If the plan fails, escalation. v1: after `needs_human`, the operator can ask the LLMPlanner for an alternative plan starting from the current state *(not implemented yet)*.

---

## 8. Testing strategy

This section is the heart of the spec. Every level must exist before the milestone that requires it.

### 8.1 Pyramid

| Level | What it tests | With what | Where it runs | Target duration |
|-------|---------------|-----------|---------------|-----------------|
| **Unit** (`tests/unit`) | Skills (pre/post), Executor, plan validation, Safety Monitor, metrics and bench, console, episode and schemas, LeRobot export, Planner (with a fake LLM client) | `FakeAdapter`, `FakePerceiver`, `ScriptedHuman`, hand-built `WorldState` | CI, every commit | < 30 s total |
| **Contract** (`tests/contract`) | That every `RobotAdapter` honors the same contract, as every robot profile | The same suite parametrized over `FakeAdapter` and `SimAdapter`, each as the G1 and as the Go2; the hardware adapter at M4.1, selected by an environment flag and run only with the robot connected in the fenced area | CI (Fake, Sim); lab (hardware) | < 2 min (sim) |
| **Scenario** (`tests/sim`) | A whole plan in a scene; every golden planner plan runs; Ctrl+C operator stop; robot time (watchdog, monitor, plan deadline); physics locomotion: both robots walk to a pose, the Go2 climbs a ramp and a kerb, an obstacle blocks, a shove makes the G1 fall, a physics episode replays the same | Headless MuJoCo, YAML scenes, assertions on the final `WorldState` and on the events. Physics tests assert only outcomes measured robust (8 of 8 trials), since physics differs slightly between machines | CI, every commit | < 5 min |
| **Golden episode** (`tests/golden`) | That a change does not alter behavior on recorded runs | Four recorded episodes run again with their plan, scene, noise, seed and operator answers; steps, outcomes, retries, operator requests, safety events, final status and final position are compared (`spingi replay`) | CI, every commit | < 1 min |
| **Architecture** (`tests/test_architecture.py`) | Import rules of section 11 | AST scan of `spingi/core` | CI, every commit | < 1 s |
| **Licensing** (`tests/test_licensing.py`) | That the package's `LICENSE` and `NOTICE` copies equal the repository's, and that the viewer serves the G1 license | file comparison | CI, every commit | < 1 s |
| **Robustness** | Retry and escalation under noise; walking: drift, blocked paths, falls | `spingi bench` with `SimPerceiver` at 20–40 % false negatives and position noise, `spingi bench --physics` with the robots walking, and `spingi bench --realistic` with drifting odometry corrected by landmarks, a noisy camera and markers read from the frames (the report adds the worst pose error of each run, the landmark corrections and the anomalies reported). Injected adapter latency *(not implemented yet in bench)* | on demand (`make bench`); CI nightly *(not set up yet)* | < 20 min |
| **Sim2real gate** | That a skill may move to the robot | Numerical metrics (see 8.4), `spingi bench --gate` | manual, per skill | – |
| **Lab** | Skills on the robot in a fenced area | The checklist of `docs/lab-checklist.md` signed per session, mandatory recording of every run | lab (M4.1 on the Go2, M4.2 on the G1) | – |

As of 2026-11-01 the runtime suite has 278 tests and runs in about 25 seconds; rendering tests skip themselves without an OpenGL context. No test calls the network. CI is GitHub Actions (`.github/workflows/ci.yml`), on every push to `main` and every pull request: for the runtime `ruff check`, `ruff format --check` and the tests, with MuJoCo rendering through EGL; for the viewer `npm ci`, an audit of the production dependencies, the tests and the build. Actions are pinned by commit SHA and the workflow has read-only permissions.

### 8.2 Concrete examples

```python
# Unit: pick precondition
def test_pick_requires_known_pose_within_reach_and_free_hand():
    skill = PickSkill()
    assert not skill.preconditions(PickParams(object_id="red_box_01"), world()).ok   # unknown object
    no_pose = world(objects={"red_box_01": red_box(with_pose=False)})
    assert not skill.preconditions(PickParams(object_id="red_box_01"), no_pose).ok

# Unit: executor escalation
async def test_precondition_failure_escalates_without_useless_retries(make_executor):
    human = ScriptedHuman(default="abort")
    executor, adapter, log = make_executor(human=human)
    plan = TaskPlan(id="p", steps=[Step(skill="navigate", params={"to": "nowhere"},
                                        on_failure={"retry": 2, "then": "needs_human"})])
    result = await executor.run(plan, world())
    assert result.status == "aborted"
    assert log.count("skill.precondition_failed") == 1 and log.count("step.retry") == 0
    assert log.count("human.request") == 1

# Contract: every adapter clamps the speed (FakeAdapter and SimAdapter, built with speed_cap=0.6)
async def test_requested_speed_above_cap_is_clamped(adapter):
    await adapter.walk_to(Pose2D(x=0.5, y=0), max_speed=5.0)
    assert adapter.last_applied_speed <= 0.6

# Scenario
async def test_material_runner_delivers_the_box_in_the_warehouse(tmp_path):
    executor, adapter, log, state = make(WAREHOUSE, sim_perceiver=True, record_dir=tmp_path)
    result = await executor.run(load_plan("plans/demo_material_runner.yaml"), state)
    assert result.ok and result.steps_completed == 8
    box = result.final_state.objects["red_box_01"].pose
    assert 8.1 < box.x < 8.6 and 6.7 < box.y < 7.3     # on the workstation table

# Safety: watchdog
async def test_watchdog_refuses_any_motion_without_heartbeat():
    t = [0.0]
    adapter = FakeAdapter(watchdog_ms=200, clock=lambda: t[0])
    t[0] = 0.5                                          # 500 ms without heartbeat
    with pytest.raises(WatchdogExpired):
        await adapter.walk_to(Pose2D(x=5, y=0), max_speed=0.5)
    with pytest.raises(WatchdogExpired):
        await adapter.move_arm("right", Pose3D(x=0, y=0, z=1), duration_s=1)

# Safety: geofence on robot time, terminal e-stop
async def test_leaving_the_geofence_estops_and_ends_the_run():
    ...                                                 # monitor armed, plan asks for a target outside the fence
    assert result.status == "estop" and adapter.estopped
    assert monitor.tripped and log.count("safety.geofence") == 1
    assert adapter.pose.x < 4.3                         # stopped within one check (0.2 s of robot time) past x = 4
    assert human.requests == [] and log.count("step.retry") == 0
```

### 8.3 Simulation scenes

Scenes are declarative YAML files. The same file gives the initial `WorldState`, the safety limits, the routes for the planner and, in simulation, the MuJoCo scene (floor, location markers, obstacles with collisions, objects). It has one schema, `SceneFile` (`spingi/scenes.py`, published as `docs/schemas/scene.schema.json`), which every reader goes through: unknown keys, non-finite numbers, a marker id used twice, a route that names an unknown location and a ground that does not reach the geofence are errors, reported together before anything starts (ADR-0028). `spingi check` adds warnings from the scene's geometry, and `spingi map` draws it from above:

```yaml
# sim/scenes/warehouse_small.yaml (abridged)
robot:
  pose: { x: 0.0, y: 0.0, yaw: 0.0 }
  battery_pct: 100
locations:
  dock:          { pose: { x: 0.0, y: 0.0, yaw: 0.0 } }
  aisle_in:      { pose: { x: 4.0, y: 0.0, yaw: 1.57 } }
  shelf_A:       { pose: { x: 4.0, y: 3.0, yaw: 0.0 } }
  workstation_B: { pose: { x: 8.0, y: 7.0, yaw: 0.0 }, tolerance_m: 0.2 }
obstacles:
  - { x: 5.1, y: 3.0, w: 0.5, d: 4.0, h: 1.6 }   # rack A
objects:
  red_box_01: { cls: red_box, marker_id: 7, pose: { x: 4.75, y: 3.0, z: 0.95 } }
safety:
  geofence: { x_min: -1.0, x_max: 10.0, y_min: -1.0, y_max: 9.0 }
  max_speed: 0.8
  min_battery_pct: 5
routes:
  dock->shelf_A: [aisle_in]
```

Perception noise is not part of the scene: it is a run setting (`--noise`, `--sigma`, `--seed`) recorded in the episode manifest so that `spingi replay` can repeat the run. Obstacles and objects may carry a `color` (`"#rrggbb"`) for the simulator and the viewer; an object without a `z` rests on whatever is under it.

**Ground** (ADR-0015). Without a `terrain` section the floor is flat indoor concrete. With one, the scene has ground:

```yaml
# sim/scenes/yard_outdoor.yaml (abridged)
terrain:
  extent: { x_min: -3, x_max: 25, y_min: -8, y_max: 9 }   # must cover the geofence
  cell_m: 0.1                       # height-field spacing, 0.08 to 0.25 m
  seed: 11                          # roughness noise: the same ground on every run
  surface: asphalt                  # floor, concrete, asphalt, gravel, dirt, grass
  regions:                          # later regions win where they overlap
    - { surface: gravel, x: [3, 12], y: [-8, -2] }
    - { surface: dirt, x: [12, 25], y: [-3, 1], roughness_m: 0.02 }
  ramps:
    - { x: [12.5, 16.0], y: [3.5, 5.5], from_m: 0.0, to_m: 0.45, along: x }
  raised:
    - { x: [-3, 14], y: [5.5, 9], height_m: 0.10 }      # a kerb and the pavement behind it
landmarks:                          # AprilTags at known places, to correct the drifting pose (ADR-0016)
  - { marker_id: 41, x: 13.2, y: 0.7, facing: -2.642, size_m: 0.3 }          # on a post; facing in radians
  - { marker_id: 48, x: 6.55, y: 7.49, facing: -1.5708, height_m: 0.45, size_m: 0.3, post: false }  # on a wall
```

Each surface has a grip (sliding friction 0.5 to 0.9) and a roughness (standard deviation 0 to 2 cm, overridable per region up to 10 cm) that fades into its neighbours' over a quarter of a metre. Roughness is carried by height fields; ramps and raised areas are solid boxes, flat on top with vertical sides. Ramps are at most 45 degrees, heights 0 to 3 m (no pits). In kinematic mode the base follows the ground's height; in physics mode the robot walks on it. Episodes of a scene with ground carry `terrain.json` for the viewer.

Rules: one scene per use case (`lab_small`, `lab_blocked`, `lab_geofence`, `warehouse_small` indoors; `yard_outdoor`, a patrol for the Go2 over asphalt, gravel, dirt, a ramp to a loading dock and a kerb, and `test_track`, a straight course from concrete to a 15 cm step, outdoors), several noise settings per scene. Scenes are test data, versioned with the tests. Scenes meant for physics runs are written for walking robots: kerbs approached square on, about 0.6 m of clearance from obstacles along a route.

Validation: names of locations, objects, classes and routes (both ends and every waypoint) match `^[A-Za-z0-9_-]{1,64}$`, and every number is finite (no NaN or infinity in poses, the geofence or the limits). Names and numbers are checked when the world is loaded and again when `SimAdapter` generates the MJCF (location and object names, positions, obstacle and object sizes, which must also be positive), so nothing unchecked reaches the simulator's XML. The robot model directory (G1 or Go2, from the profile) is resolved from the location of the `spingi` package, never from the working directory; the generated MJCF goes next to it under a unique name (concurrent runs do not collide) and is deleted once MuJoCo has loaded it.

### 8.4 Sim2real gate (per skill)

A skill moves from sim to the robot only if, over the last 100 runs in sim with noise enabled:

| Metric | Threshold |
|--------|-----------|
| Success rate | ≥ 95 % |
| `needs_human` | ≤ 5 operator requests per 100 runs |
| `FATAL` | 0 runs |
| Safety violations (geofence, low battery) | 0 |
| p95 duration | within the plan's `deadline_s` (robot time), when the plan declares one: `spingi bench` reports simulated time p50 and p95 and checks p95 against the budget |

And, on the robot, before leaving the lab: the same metrics over ≥ 50 runs in a fenced area.

The gate is implemented in `spingi.metrics.Gate` and checked by `spingi bench` (`--gate` sets the exit code). Today it is applied to a whole plan, which exercises several skills at once; `--runs` defaults to 50, `make bench` uses 100. With `--physics` the robot walks: drift, blocked paths and falls appear as retries, operator requests and fatal runs, and the report counts the falls among the fatal runs. Each run's seed changes the start pose by up to 3 cm and 3 degrees, as real runs differ. With `--realistic` the robot does not know where it is exactly either (ADR-0016): the report adds, from the simulator's `sim.arrival` events, the worst gap of each run between where the robot was and where it believed it was (p50 and p95), the landmark corrections and the tags expected and not seen per run, and the anomalies the inspections reported, which in a scene where everything is in place are false alarms. The gate itself is unchanged: a run that reports success at the wrong place is visible in those numbers, not in the success rate.

### 8.5 Product metrics

- **Task success rate** per task type.
- **Time per task** (p50, p95); in simulation, simulated time.
- **Human interventions per 100 tasks.**
- **Retries per task.**
- **Uptime** (operating hours / planned hours) *(not implemented yet: needs the robot)*.
- **Safety incidents** (any unplanned `estop`).

They are computed from the event log (`spingi.metrics`). No metric requires extra instrumentation: if the log is complete, the metrics come for free (P6).

---

## 9. Observability

- **Event log**: JSONL per run, in `runs/<run_id>/events.jsonl`.
- **Recording**: the run folder is the episode (`docs/episode-format.md`): manifest, copies of plan and scene, events, the trajectory sampled at 10 Hz of simulated time, the camera frames taken by `detect`, `inspect` and `navigate` in `frames/`, with `--camera-video` what the head camera saw, continuously, in `head.mp4` (ADR-0017), and with `--record` a third-person video `run.mp4`. `--zip` packs it.
- **Replay**: `spingi replay <episode_dir>...` runs the episode again with the plan, scene, adapter, noise, seed and operator answers it recorded, and compares the behaviour (section 8.1). The Viewer replays an episode visually in the browser.
- **Dashboard v0**: a page that reads the logs and shows the metrics of §8.5 *(not implemented yet)*. Today `spingi bench` writes the metrics to `runs/bench-<id>/report.json` and `runs.jsonl`.
- **Operator console v0** (ADR-0008): in the terminal, with `--operator console`. One line per meaningful event, a prompt with the offered answers when there is a `human.request` (`retry / skip / abort`, or `continue / abort` for `wait_for_human`), Ctrl+C as the STOP button. The answer is read in a daemon thread, so an unanswered prompt never keeps the process alive; a closed stdin answers `abort`. Control characters are stripped from everything the console prints (plan text, reasons, model output), so nothing can forge or erase lines on the screen that supervises the robot.

---

## 10. Technology choices

| Choice | Rationale | Alternative discarded |
|--------|-----------|-----------------------|
| Python 3.11+ | Unitree SDK, MuJoCo, ML ecosystem. | C++ in the core: premature. |
| `pydantic` v2 | Validation and JSON for free on every contract. | plain dataclasses: no validation. |
| `asyncio` | Concurrent safety monitor and console without threads (the one exception is the console's blocking `input()`, read in a daemon thread). | threads: harder to test. |
| MuJoCo ≥ 3.3.6 (`sim` extra; 4.1 in `uv.lock`), G1 and Go2 models from mujoco_menagerie | Fast, headless, runs in CI without a GPU, both models available under BSD-3. | Isaac Sim as the only sim: heavy, needs a GPU, not in CI. |
| Isaac Lab (optional) | Only for RL training of policies (locomotion, grasp), outside the runtime. | – |
| `unitree_sdk2_python` | Official SDK for the G1 and the Go2, same DDS transport *(not used yet, M4)*. | ROS2 driver: heavy dependency. |
| Claude API, structured output (`anthropic`, `llm` extra) | Planner with validated structured output (ADR-0010). Model and provider replaceable behind `LLMPlanner`. | Forced tool use: rejected by current Claude models. |
| AprilTag + fixed-class detector *(not implemented yet)* | Robust, zero training for locations. | VLM right away: slow, non-deterministic, hard to test. |
| `pandas` + `pyarrow` (`export` extra) | Parquet files of the LeRobot v3.0 export (ADR-0009). | – |
| `imageio` + `imageio-ffmpeg` (`sim` extra) | Head-camera PNG frames, the head camera's video and the third-person video (H.264). | – |
| `trimesh` + `scipy` (`sim` extra) | Only for `scripts/export_glb.py`, which exports a robot model for the Viewer, and for converting vendored meshes. | – |
| `pytest` + `pytest-asyncio`, `ruff` (`dev` extra) | Standard. Ruff rules `E`, `F`, `I`, `B`, `UP` plus `S` (bandit), `ASYNC`, `SIM`, `RUF`, `PIE`, `BLE`: every blind `except` says why. | – |
| YAML for plans and scenes | Readable, diffable, not Turing-complete. | Custom DSL: over-engineering. |

Core dependencies: `pydantic`, `pyyaml`. Everything else is in the adapters and in optional extras (`dev`, `sim`, `export`, `llm`).

---

## 11. Repository layout

```
.
├── .github/workflows/ci.yml   # CI: runtime and viewer
├── SECURITY.md                # threat model, how to report
├── docs/                      # this spec, episode format, JSON schemas (docs/schemas/)
├── adr/                       # architecture decisions
├── runtime/                   # project 1: Physical Agent Runtime
│   ├── spingi/
│   │   ├── core/              # types, ports, clock (WallClock), skill + registry, plan, executor, events, ScriptedHuman
│   │   ├── skills/            # one skill per file
│   │   ├── planner/           # StaticPlanner, LLMPlanner, plan schema, golden-case evaluation
│   │   ├── safety/            # SafetyMonitor, SafetyLimits, Geofence
│   │   ├── perception/        # FakePerceiver, SimPerceiver, MarkerPerceiver (AprilTags), the camera's view rule
│   │   ├── adapters/          # fake.py, sim_mujoco/ (the real robots' adapter at M4)
│   │   ├── console/           # terminal operator console
│   │   ├── export/            # LeRobot v3.0 exporter
│   │   ├── api.py             # the public Python surface (ADR-0029): cli and the MCP server are skins over it
│   │   ├── mcp_server.py      # MCP server for coding agents, simulation only (ADR-0030); imports only spingi.api
│   │   ├── guides/            # workflow, scene, plan, landmarks: what an agent is given to read
│   │   └── *.py               # cli, session, bench, metrics, replay, episode, scenes (the scene schema), scene_check,
│   │                          # scene_map, robots, assets, dotenv; shift, sites (the site schema), places (ADR-0032), timeline (ADR-0035), feed (ADR-0040)
│   ├── plans/                 # TaskPlan YAML; plans/golden/ holds the planner cases
│   ├── sites/                 # site YAML: what a shift serves (inside the wheel too)
│   ├── events/                # timeline YAML: what happens outside the robot during a simulated shift
│   ├── sim/scenes/            # YAML scenes (plans/ and sim/ travel inside the wheel as spingi/_assets, ADR-0027)
│   ├── sim/models/            # G1 and Go2 models (mujoco_menagerie), one folder each with its license
│   ├── sim/policies/          # walking policies for physics locomotion (numpy weights + settings + license)
│   ├── scripts/               # gen_schemas, record_golden, record_samples, export_glb, import_policies, wheel_smoke
│   ├── runs/                  # output (gitignored)
│   ├── tests/                 # unit · contract · sim · golden · test_architecture.py · test_licensing.py
│   ├── LICENSE, NOTICE        # copies of the root files shipped in the wheel, kept equal by a test
│   └── pyproject.toml
└── viewer/                    # project 2: web replayer for episodes (see episode-format.md)
```

Rule: `spingi/core` imports nothing from `adapters`, `skills`, `planner`, `perception`, nor ROS; its only third-party imports are `pydantic` and `yaml`. `spingi.api` imports neither the command line nor the MCP server, and nothing in the package imports the command line (ADR-0029). The runtime does not know about the viewer: they talk only through the episode format. The dependency graph is acyclic and is verified by a test (`tests/test_architecture.py`, a simple AST script).

---

## 12. Milestones

| ID | Name | Content | Acceptance criterion (verifiable) | Status |
|----|------|---------|-----------------------------------|--------|
| **M0** | Skeleton | Types, `WorldState`, `Skill`, `TaskPlan`, `FakeAdapter`, Executor, event log, 2 skills (`navigate`, `say`) | A 3-step plan runs on `FakeAdapter`; 100 % unit tests green in CI in < 30 s | Done (2026-10-01). Measured by `test_three_step_plan_runs_on_fake_adapter` and the unit suite in CI |
| **M1** | Sim navigation + inspection | `SimAdapter` MuJoCo with the G1, `warehouse_small` scene, `SimPerceiver`, `inspect` skill, Safety Monitor (watchdog, geofence, speed cap) | "4-point inspection round" scenario: 20/20 runs green in CI; safety tests that prove every layer | Done (2026-10-02). Kinematic base (ADR-0006); the inspection round runs in `lab_small` (`warehouse_small` arrived with M2). Measured by the scenario tests (inspection round, geofence, wall, speed cap), run on every commit; a run without noise is deterministic |
| **M2** | Sim transport | `detect`, `pick`, `place` with markers, `wait_for_human`, console v0, robustness tests with noise | `move_red_box` scenario: ≥ 95 % over 100 runs with noise; correct escalation on failures | Done (2026-10-04). `detect`, `pick`, `place` with a kinematic grasp (ADR-0007, ground-truth perception, no markers yet), `navigate` with `via`, `wait_for_human`, terminal console (ADR-0008), `spingi bench` with the gate, LeRobot export (ADR-0009). Measured with `make bench`: `demo_material_runner` in `warehouse_small`, 100 runs, 20 % false negatives, 0.02 m position noise: 100 % success, 0 operator requests, 0 fatal runs, 0 safety violations. Escalation covered by unit tests and the `blocked_wall_operator` golden episode |
| **M3** | Planner | `StaticPlanner`, `LLMPlanner`, golden plans, replay | 10 natural-language requests → plans equivalent to the golden ones; validation rejects malformed plans | Done (2026-10-04). `LLMPlanner` with structured output (ADR-0010), ten golden cases, `spingi eval-planner`, `spingi replay` with three golden episodes in CI. Measured with `spingi eval-planner` and `claude-opus-5-5`: 10 of 10 equivalent, 9 at the first attempt and 1 after the validation round, 3 to 7 seconds per plan |
| **M4.0** | Ready for a robot (no robot needed) | Perception on real images: AprilTag localization and detection (`MarkerPerceiver`), exercised in MuJoCo on rendered frames with tags on the objects, so the same code that will read the real camera is tested in CI; the lab safety checklist (`docs/lab-checklist.md`); ADRs for Q10 (locomotion) and Q11 (where the runtime runs); the hardware command timeout as a rule of the adapter contract (§3.5); the p95 duration check of the gate (§8.4); contract tests runnable against a connected robot behind an environment flag | The inspection round passes in simulation with `--perception markers` (tags read from the rendered images, not from the ground truth); the checklist exists and is referenced by M4.1; the two ADRs are written; `spingi bench --gate` checks p95 against the plan budget | In progress (2026-11-01). Done: markers, checklist, ADR-0013 and ADR-0014 (proposed), timeout rule, p95 check; physics locomotion and outdoor ground (ADR-0015) added on 2026-11-01, so that the runtime meets drift, blocked paths and falls before the robot; drifting odometry, landmarks and a noisy camera (ADR-0016) on the same day, so that it meets a robot that does not know exactly where it is; the head camera's video in the episode and the viewer (ADR-0017) on 2026-11-02, so that people see what the robot saw. Left: contract tests against a connected robot |
| **M4.1** | First robot in the lab: the Go2 | One Unitree adapter on `unitree_sdk2_python`, parametrized by the robot profile (ADR-0012); the Go2 first because it is cheap, its locomotion API is mature and the two gate skills need no arm; contract tests with the robot connected; sim2real gate on `navigate` and `inspect` | Gate of §8.4 passed for 2 skills over ≥ 50 fenced runs; complete recording of every run; the lab safety checklist signed for every session | Not started (needs a Go2 and a fenced area) |
| **M4.2** | The G1 in the lab | The same adapter and gate on the G1; the arm and hand methods of the port on real hardware | Gate passed for `navigate` and `inspect` on the G1; `gripper` and `move_arm` exercised in the contract tests | Not started (needs a G1) |
| **M5** | Pilot-ready | `pick`/`place` on the G1 with standard containers (after M4.2), metrics dashboard, operating procedures | Gate passed for 4 skills; 1 day of continuous operation in the lab without `FATAL` | Not started |

| **A2** | A shift in simulation | One robot serves a site's schedule for hours: missions on a schedule, transits between places, a dock and its charge, one episode per mission and a shift report (ADR-0032), phase 1 of the mission layer; an alarm becomes a mission that interrupts the one in progress between two steps (ADR-0035), phase 2; a transit takes no edge of the ground its robot cannot walk (ADR-0036); the ground stops a foot before it is caught between two of its cells (ADR-0037); a coding agent checks a site and runs a shift through the MCP server (ADR-0038); a program sends events to a running shift, which then runs at the pace of the wall clock and tells its queue (ADR-0040), phase 3 | Eight simulated hours of the yard patrol every 15 minutes, walking (`spingi shift yard_shift --for 8h --mode physics`): every round started and succeeded, the battery never under the floor, every episode valid | In progress (2026-11-28). Phase 1 done: gliding, 32 of 32 rounds; walking, with 0.4.0 on MuJoCo 3.14, seed 0 ends at 6:47 as `estop` after 26 of 28: a Go2 foot caught in the ground on its dock leaves it down without tipping over, called a fall since ADR-0033. How a walking shift ends moves with the seed and the MuJoCo version (ADR-0034). Phase 2 done in simulation (2026-12-16): twenty alarms during the patrols of `yard_alarms`, gliding, 60 of 60 over three seeds looked at in the right place, p95 94 s; walking, every one of 30 shifts ended on the transit home from the loading dock, a straight leg that left the ramp by its side. Since ADR-0036 the transit goes by the foot of the ramp: walking, 21 of 30 shifts completed, and eight of the other nine ended with a foot caught in the ground. Since ADR-0037 no foot is caught: walking, 29 of 30 shifts complete and 580 of 581 alarms are looked at in the right place, p95 143 s, and the eight-hour patrol completes 32 rounds of 32 on nine seeds of ten. The 10 cm curb stays the Go2's stated limit: it tips over past it about once in 260 climbs (it ended 2 walking shifts of 40) after a hind shin is caught on the curb's edge, and nothing the walk asks of the policy was found to prevent it (2026-12-21, ADR-0039). The MCP tools of a shift are done (2026-12-20, ADR-0038). Phase 3 done in simulation (2026-12-22, ADR-0040): an alarm typed during a patrol of `yard_alarms` interrupts it at the end of the step in progress and is looked at in the right place, 92 s after the alarm gliding and 95 s walking; the guide's connector, 47 lines, takes a camera's alarm over a local webhook and serves the queue. In real time the simulator's clock falls behind the wall clock while the robot moves, 14 % gliding and 20 % walking: not corrected. What is left of the mission layer waits for the first robot |
| **A1** | Usable by others | The package installs with one line and simulates without the repository (ADR-0027); scenes are checked like plans; a public Python API; an MCP server for coding agents | From an empty folder and the wheel alone, `spingi run demo_inspection_round --adapter sim` succeeds; an MCP client creates a scene, saves it and runs a plan on it. Both in CI | Done (2026-11-24). The wheel carries the simulator's assets and samples have names, checked by `make wheel-smoke` in CI; scenes have one strict schema, geometry checks and a map (ADR-0028); `spingi.api` is the public Python surface (ADR-0029); `spingi mcp` serves it to coding agents, in simulation only (ADR-0030), with a test in which an MCP client goes from a misspelled scene to a saved one and runs a plan in it; a release is a tag (ADR-0031), and the tag `v0.2.0` published the package on PyPI |

M0–M3, M4.0 and A1 do not require a robot. A1 is about adoption, not about a robot: it runs alongside M4. The M3 planner evaluation calls the Claude API and is run on demand, not in CI. M4.1 and M4.2 need the hardware, a fenced area and the signed checklist; their contract tests run only with the robot connected, never in CI.

**Status as of 2026-10-04: M0 to M3 complete.** 176 runtime tests green in about 12 seconds. Clarifications that emerged during implementation are normative and now part of the contracts: a `$step.field` reference is always the whole value of a parameter (§3.4); `on_failure.then: needs_human` stops the robot before asking, and the operator's `retry` answer resets the step's retry budget, at most three times per step (§4). A review before M4 added robot time, the terminal e-stop and latched safety stops (ADR-0011, §3.5, §4, §5). Robot profiles and capabilities, with the Go2 quadruped as a second robot in simulation, followed on 2026-10-09 (ADR-0012, §1.1, §3.5): 219 runtime tests. M4 was then split into M4.0 (prerequisites without a robot), M4.1 (the Go2 in the lab) and M4.2 (the G1), because neither a robot nor a fenced area is available yet and the perception and procedure work can be done first. M4.0 landed the same day: `MarkerPerceiver` on rendered frames, the lab checklist, ADR-0013 and ADR-0014 (proposed), the hardware timeout rule, the p95 check; 233 runtime tests. On 2026-11-01 the simulator learned to walk (ADR-0015): learned walking policies for both robots in physics mode, falls and stuck walks reported to the runtime, ground with surfaces, ramps and kerbs, two outdoor scenes, and episodes the viewer replays with moving legs; 278 runtime tests.

---

## 13. Open questions and ADRs

| # | Question | Decision | ADR | Decide by |
|---|----------|----------|-----|-----------|
| Q1 | ROS2 in the core? | Decided: no (see §2.2) | [0001](../adr/0001-no-ros2-in-core.md) | M0 |
| Q2 | Core stack? | Decided: pure Python, pydantic, asyncio; MuJoCo for CI | [0002](../adr/0002-python-pydantic-asyncio-stack.md) | M0 |
| Q3 | How does the LLM act on the robot? | Decided: it proposes a declarative plan, the runtime executes it | [0003](../adr/0003-llm-proposes-runtime-disposes.md) | M0 |
| Q4 | Plan and scene format? | Decided: YAML data without control flow | [0004](../adr/0004-plans-and-scenes-as-yaml.md) | M0 |
| Q5 | Episode format: our own JSONL or native `LeRobotDataset`? | Decided: our episode with the JSONL event log as source of truth, plus a LeRobot v3.0 exporter | [0005](../adr/0005-jsonl-event-log-as-source-of-truth.md), [0009](../adr/0009-lerobot-export-derived-format.md) | M2 |
| Q6 | G1 model for MuJoCo: official `unitree_mujoco` or MJCF from `mujoco_menagerie`? | Decided: mujoco_menagerie, base moved kinematically | [0006](../adr/0006-kinematic-sim-adapter-with-g1-model.md) | M1 |
| Q7 | Grasp in v0: predefined positions for a standard container or a learned policy? | Decided: predefined, kinematic in simulation | [0007](../adr/0007-predefined-kinematic-grasp.md) | M2 |
| Q8 | Console: CLI/TUI or web? | Decided: terminal console in v0 | [0008](../adr/0008-terminal-operator-console.md) | M2 |
| Q9 | Planner output: tool use or structured output? | Decided: structured output, validated like any plan | [0010](../adr/0010-llm-planner-structured-output.md) | M3 |
| Q10 | Locomotion: vendor controller or our own policy? In simulation, a pre-trained policy or the kinematic base? ("ADR-002" in the first draft of this spec, cited by ADR-0006) | Robot: the vendor's controller (proposed). Simulator: decided, both: the kinematic base by default, published pre-trained policies in physics mode | [0013](../adr/0013-locomotion-vendor-controller.md), [0015](../adr/0015-physics-locomotion-and-outdoor-ground.md) | M4.0 |
| Q11 | Where the runtime runs ("ADR-006" in the first draft): on-board (Orin) or laptop + network? | Open. Preferred: laptop in the lab; on-board for the pilot | written in M4.0 | M4.0 |
| Q12 | Which clock do the safety layers use in a simulation faster than real time? What does an e-stop do to a run? | Decided: the robot's clock (simulated time in MuJoCo) for monitor, watchdog and deadlines; an e-stop ends the run with status `estop`, no retries | [0011](../adr/0011-robot-time-and-terminal-estop.md) | M3+ |
| Q13 | One robot or several per run? Which robot first on hardware? | Decided: one robot per run, chosen by a profile with capabilities; the Go2 opens M4 because the gate skills need no arm | [0012](../adr/0012-robot-profiles-and-capabilities.md) | M3+ |
| Q14 | Perception on the real robot: what does `navigate` localize with, what does `inspect` detect with, before any learned model? | `navigate`: AprilTag landmarks read by `MarkerPerceiver` correct the drifting odometry, decided and measured in simulation (ADR-0016), to be checked on the robot. `inspect`: AprilTags on containers; a fixed-class detector later | [0016](../adr/0016-drifting-odometry-landmarks-and-camera-noise.md) | M4.0 |

ADR format: title, context (5 lines), decision (3 lines), consequences (5 lines). One file per ADR in `adr/`, starting from `adr/template.md`.

---

## Appendix A: Glossary

- **Skill**: atomic action with verifiable preconditions and postconditions.
- **TaskPlan**: declarative sequence of skills with a failure policy.
- **WorldState**: symbolic state of the world known to the runtime.
- **Adapter**: translator between the runtime and a robot (real or simulated).
- **Episode / run**: a single, recorded execution of a plan.
- **Sim2real gate**: numerical thresholds that authorize execution on the robot.
- **Supervised mode**: an operator can stop the robot at any time and is required for `human.request`.
