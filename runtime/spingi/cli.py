"""Command line.

  spingi run <plan.yaml> [--scene S] [--adapter fake|sim] [--robot g1|go2] [--operator auto|console] [--view] ...
  spingi bench <plan.yaml> [--scene S] [--adapter fake|sim] [--robot R] [--runs N] [--noise P] [--sigma M] [--gate]
      either with [--physics] [--drift] [--camera-noise] [--perception markers], or all four at once: --realistic
  spingi export lerobot <episode_dir>... --out <dataset_dir>
  spingi plan "<request>" [--scene S] [--robot R] [--out plan.yaml] [--run ...]  (needs the llm extra and an API key)
  spingi eval-planner [--cases plans/golden/planner_cases.yaml]        (needs the llm extra and an API key)
  spingi replay <episode_dir> [<episode_dir>...]
  spingi skills [--robot R]
  spingi robots
  spingi scenes [--show NAME]
  spingi plans [--show NAME]
  spingi check <scene.yaml> [--plan plan.yaml] [--robot R] [--strict]
  spingi map <scene.yaml> [--plan plan.yaml] [--out map.png]
  spingi shift <site.yaml> [--for 8h] [--events FILE|-] [--mode fake|kinematic|physics|realistic] [--check] ...
  spingi sites [--show NAME]
  spingi mcp [--root DIR] [--runs-dir DIR]                             (needs the mcp extra)
  spingi --version

A plan or a scene is a file, or the name of a sample (`spingi plans`, `spingi scenes`): `spingi run
demo_inspection_round --adapter sim` runs from any folder.

The MuJoCo viewer on macOS requires `uv run mjpython -m spingi.cli run ... --view`.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path

from spingi import __version__, api
from spingi.assets import (
    DEFAULT_SCENE,
    PLANS_DIR,
    UnknownSample,
    resolve_plan,
    resolve_scene,
    resolve_site,
    resolve_timeline,
)
from spingi.core.events import EventLog
from spingi.core.human import ScriptedHuman
from spingi.core.plan import PlanError, load_plan
from spingi.dotenv import load_dotenv
from spingi.robots import DEFAULT_ROBOT, PROFILES, get_profile
from spingi.scenes import SceneError, load_scene
from spingi.session import MODES, SessionConfig, new_run_id, run_session
from spingi.skills import default_registry

ROBOTS = sorted(PROFILES)
PLAN_HELP = "a plan file, or the name of a sample (spingi plans)"
LIVE = "-"  # `shift --events -`: events posted on standard input while the shift runs
SCENE_HELP = f"a scene file, or the name of a sample (spingi scenes); default: {DEFAULT_SCENE}"
ADAPTER_HELP = (
    "fake: in-memory robot, instant moves, no physics; its camera sees objects within 3 m and 40 degrees either side "
    "of the heading, as in sim. sim: the robot in MuJoCo"
)


def main(argv: list[str] | None = None) -> int:
    _, ignored = load_dotenv()  # runtime/.env only, allow-listed keys only, never overriding exported variables
    if ignored:
        print(
            f"runtime/.env: ignored variables not allowed in this file: {', '.join(sorted(ignored))}", file=sys.stderr
        )
    args = _parser().parse_args(argv)
    if args.cmd == "skills":
        return _skills(args)
    if args.cmd == "robots":
        return _robots()
    if args.cmd == "scenes":
        return _samples(api.scenes(), api.read_scene, args.show)
    if args.cmd == "plans":
        return _samples(api.plans(), api.read_plan, args.show)
    if args.cmd == "sites":
        return _samples(api.sites(), api.read_site, args.show)
    if args.cmd == "shift":
        return asyncio.run(_shift(args))
    if args.cmd == "check":
        return _check(args)
    if args.cmd == "map":
        return _map(args)
    if args.cmd == "mcp":
        return _mcp(args)
    if args.cmd == "export":
        return _export(args)
    if args.cmd == "plan":
        return _plan(args)
    if args.cmd == "eval-planner":
        return _eval_planner(args)
    if args.cmd == "replay":
        return asyncio.run(_replay(args))
    if args.cmd == "bench":
        return asyncio.run(_bench(args))
    return asyncio.run(_run(args))


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="spingi", description="Physical Agent Runtime for legged robots")
    parser.add_argument("--version", action="version", version=f"spingi {__version__}")
    sub = parser.add_subparsers(dest="cmd", required=True)

    run = sub.add_parser("run", help="run a plan once and write an episode")
    _session_args(run)
    run.add_argument(
        "--operator",
        choices=["auto", "console"],
        default="auto",
        help="who answers when a step needs a human: a fixed policy (auto) or you, on the terminal",
    )
    run.add_argument(
        "--on-failure", choices=["abort", "skip", "retry"], default="abort", help="answer used by --operator auto"
    )
    run.add_argument("--view", action="store_true", help="open the MuJoCo viewer (only with --adapter sim)")
    run.add_argument("--record", action="store_true", help="save a video of the run to runs/<id>/run.mp4")
    run.add_argument(
        "--camera-video",
        action="store_true",
        help="save what the head camera sees, 10 frames per second, to runs/<id>/head.mp4: the viewer plays it "
        "alongside the replay (sim adapter; rendering it makes the run 3 to 5 times slower)",
    )
    run.add_argument("--realtime", action="store_true", help="simulate in real time instead of as fast as possible")
    run.add_argument("--zip", action="store_true", help="also create runs/<id>.zip with the episode")
    run.add_argument("--quiet", action="store_true", help="print only the final summary")
    run.add_argument(
        "--json",
        action="store_true",
        help="print the run's report as one JSON object and nothing else, for a program to read: what "
        "spingi.api.run returns (not with --operator console)",
    )

    bench = sub.add_parser("bench", help="run a plan many times with perception noise and check the sim-to-real gate")
    _session_args(bench)
    bench.add_argument("--runs", type=int, default=50)
    bench.add_argument(
        "--on-failure",
        choices=["abort", "skip", "retry"],
        default="abort",
        help="answer to operator requests during the benchmark (each request is counted)",
    )
    bench.add_argument("--gate", action="store_true", help="exit with status 1 if the gate is not passed")
    bench.add_argument("--keep-failed", action="store_true", help="save the event log of failed runs")

    export = sub.add_parser("export", help="export episodes to another format")
    export_sub = export.add_subparsers(dest="format", required=True)
    lerobot = export_sub.add_parser("lerobot", help="LeRobotDataset v3.0 (state and action, no images yet)")
    lerobot.add_argument("episodes", type=Path, nargs="+", help="episode folders (runs/<run_id>)")
    lerobot.add_argument("--out", type=Path, required=True)
    lerobot.add_argument("--fps", type=int, default=10)

    plan = sub.add_parser("plan", help="turn a request in natural language into a validated plan (LLM)")
    plan.add_argument("request")
    plan.add_argument("--scene", type=_scene_ref, default=DEFAULT_SCENE, help=SCENE_HELP)
    plan.add_argument("--out", type=Path, help="write the plan to this YAML file")
    plan.add_argument("--model", default=None, help="Claude model id (default: claude-opus-5-5)")
    plan.add_argument("--run", action="store_true", help="run the plan right away (with --adapter, --operator)")
    plan.add_argument("--adapter", choices=["fake", "sim"], default="fake", help=ADAPTER_HELP)
    plan.add_argument("--robot", choices=ROBOTS, default=DEFAULT_ROBOT, help="plan for this robot's skills only")
    plan.add_argument("--operator", choices=["auto", "console"], default="console")
    plan.add_argument("--yes", action="store_true", help="with --run: do not ask for confirmation before running")

    evalp = sub.add_parser("eval-planner", help="run the LLM planner on the golden cases and report the pass rate")
    evalp.add_argument("--cases", type=Path, default=_short(PLANS_DIR / "golden" / "planner_cases.yaml"))
    evalp.add_argument("--model", default=None)
    evalp.add_argument("--out", type=Path, default=None, help="write the JSON report here")
    evalp.add_argument("--min-pass-rate", type=float, default=1.0, help="exit with status 1 below this rate")

    replay = sub.add_parser("replay", help="run recorded episodes again and compare their behaviour")
    replay.add_argument("episodes", type=Path, nargs="+")

    skills = sub.add_parser("skills", help="list the whitelisted skills and their parameters")
    skills.add_argument("--robot", choices=ROBOTS, default=None, help="only the skills this robot can run")

    sub.add_parser("robots", help="list the robot profiles and their capabilities")

    check = sub.add_parser("check", help="check a scene, and a plan in it, before running anything")
    check.add_argument("scene", type=_scene_ref, help=SCENE_HELP)
    check.add_argument("--plan", type=_plan_ref, default=None, help="also check this plan in the scene")
    check.add_argument("--robot", choices=ROBOTS, default=DEFAULT_ROBOT, help="the robot the plan is for")
    check.add_argument("--strict", action="store_true", help="exit with status 1 on warnings too")

    scene_map = sub.add_parser("map", help="draw a scene from above as a PNG, with what the checks found")
    scene_map.add_argument("scene", type=_scene_ref, help=SCENE_HELP)
    scene_map.add_argument("--plan", type=_plan_ref, default=None, help="also mark what this plan would meet")
    scene_map.add_argument("--out", type=Path, default=None, help="default: <scene name>-map.png in this folder")

    mcp = sub.add_parser("mcp", help="serve Spingi to a coding agent over MCP (stdio), in simulation only")
    mcp.add_argument("--root", type=Path, default=Path(), help="the working folder: scenes/, plans/ and runs/ in it")
    mcp.add_argument("--runs-dir", type=Path, default=None, help="where episodes go; default: <root>/runs")

    shift = sub.add_parser(
        "shift", help="one robot serves a site's schedule for a while: missions, transits, charging (ADR-0032)"
    )
    shift.add_argument("site", type=_site_ref, help="a site file, or the name of a sample (spingi sites)")
    shift.add_argument("--for", dest="duration", default="8h", help="how long missions may start: 90m, 8h, 3600")
    shift.add_argument("--mode", choices=list(MODES), default="kinematic", help="how close to the real robot")
    shift.add_argument(
        "--events",
        type=_events_ref,
        help="a timeline of what happens outside the robot, alarms, for the triggers that wait for them (ADR-0035): "
        "a file, or a name of events/ or of the samples. Or -: events as they happen, one JSON line each on standard "
        'input, {"name": "alarm", "data": {"camera": "cam_door"}}; the shift then runs in real time (ADR-0040)',
    )
    shift.add_argument("--seed", type=int, default=0, help="for a walking robot, and for the times a timeline draws")
    shift.add_argument(
        "--on-failure", choices=["abort", "skip", "retry"], default="abort", help="answer to operator requests"
    )
    shift.add_argument("--runs-dir", type=Path, default=Path("runs"))
    shift.add_argument("--zip", action="store_true", help="also zip each episode, for the viewer")
    shift.add_argument("--check", action="store_true", help="only say whether the shift can run, and what it takes")
    shift.add_argument("--json", action="store_true", help="print the report (or the check) as one JSON object")
    shift.add_argument("--quiet", action="store_true", help="print only the summary")

    for cmd, what in (("scenes", "scene"), ("plans", "plan"), ("sites", "site")):
        samples = sub.add_parser(cmd, help=f"list the sample {cmd} that come with Spingi")
        samples.add_argument("--show", metavar="NAME", help=f"print a sample {what}, to read it or to start from it")
    return parser


def _short(path: Path) -> Path:
    """Relative to the current folder when the file is inside it: what a person would type."""
    cwd = Path.cwd().resolve()
    return path.relative_to(cwd) if path.is_relative_to(cwd) else path


def _plan_ref(value: str) -> Path:
    return _sample_or_file(resolve_plan, value)


def _scene_ref(value: str) -> Path:
    return _sample_or_file(resolve_scene, value)


def _site_ref(value: str) -> Path:
    return _sample_or_file(resolve_site, value)


def _timeline_ref(value: str) -> Path:
    return _sample_or_file(resolve_timeline, value)


def _events_ref(value: str) -> Path | str:
    """A timeline, or `-` for events posted on standard input while the shift runs."""
    return LIVE if value == LIVE else _timeline_ref(value)


def _sample_or_file(resolve, value: str) -> Path:
    """A reference that is neither a file nor a sample ends the command in one line, before anything is loaded."""
    try:
        return resolve(value)
    except UnknownSample as exc:
        raise argparse.ArgumentTypeError(str(exc)) from exc


def _samples(samples: list[api.Sample], read, show: str | None) -> int:
    if show is not None:
        try:
            print(read(show), end="")
        except UnknownSample as exc:
            print(exc, file=sys.stderr)
            return 1
        return 0
    width = max(len(sample.name) for sample in samples)
    for sample in samples:
        print(f"{sample.name:<{width}}  {sample.summary}")
    return 0


def _skills(args) -> int:
    for skill in api.skills(args.robot):
        print(skill.name, skill.parameters.get("properties", {}))
    return 0


def _robots() -> int:
    for robot in api.robots():
        print(f"{robot.alias:<4} {robot.name:<12} {robot.kind:<10} {', '.join(robot.capabilities)}")
    return 0


def _session_args(p: argparse.ArgumentParser) -> None:
    p.add_argument("plan", type=_plan_ref, help=PLAN_HELP)
    p.add_argument("--scene", type=_scene_ref, default=DEFAULT_SCENE, help=SCENE_HELP)
    adapter_help = f"{ADAPTER_HELP}; default: fake, or sim with --realistic"
    p.add_argument("--adapter", choices=["fake", "sim"], default=None, help=adapter_help)
    p.add_argument("--robot", choices=ROBOTS, default=DEFAULT_ROBOT, help="which robot the adapter stands for")
    p.add_argument(
        "--perception",
        choices=["truth", "markers"],
        default="truth",
        help="truth: ground truth from the scene (with --noise/--sigma); markers: AprilTags read from the rendered "
        "frames, as from a real camera (sim adapter, perception extra)",
    )
    p.add_argument(
        "--physics",
        action="store_true",
        help="the robot walks with a learned controller on the scene's ground, and can be blocked or fall "
        "(sim adapter; default: the base glides along the path)",
    )
    p.add_argument(
        "--drift",
        action="store_true",
        help="the robot's pose estimate drifts like real odometry; landmarks in the scene correct it (with --physics)",
    )
    p.add_argument(
        "--camera-noise",
        action="store_true",
        help="head-camera frames blurred, noisy and JPEG-compressed like a real camera's (sim adapter)",
    )
    p.add_argument(
        "--realistic",
        action="store_true",
        help="as close to the real robot as the simulator gets: --adapter sim --physics --drift --camera-noise "
        "--perception markers",
    )
    p.add_argument("--runs-dir", type=Path, default=Path("runs"))
    p.add_argument("--noise", type=float, default=0.0, help="perception false-negative rate, 0..1")
    p.add_argument("--sigma", type=float, default=0.0, help="perception position noise, metres")
    p.add_argument("--seed", type=int, default=0)


def _config(args, **settings) -> SessionConfig:
    """The session the shared options ask for; `settings` are those of one command (`run` records videos, ...).
    `--realistic` is the mode of that name (`session.MODES`); the single flags add to it."""
    if args.realistic and args.adapter == "fake":
        raise SystemExit("--realistic simulates the robot's sensors: it needs --adapter sim")
    mode = MODES["realistic"] if args.realistic else {}
    try:
        return SessionConfig(
            plan=args.plan,
            scene=args.scene,
            adapter=args.adapter or mode.get("adapter", "fake"),
            robot=args.robot,
            perception=mode.get("perception", args.perception),
            locomotion="physics" if args.physics else mode.get("locomotion", "kinematic"),
            odometry="drift" if args.drift else mode.get("odometry", "truth"),
            camera_noise=args.camera_noise or mode.get("camera_noise", False),
            runs_dir=args.runs_dir,
            perception_noise=args.noise,
            position_sigma_m=args.sigma,
            seed=args.seed,
            **settings,
        )
    except ValueError as exc:  # settings that contradict each other: one line, not a traceback
        raise SystemExit(f"spingi {args.cmd}: {exc}") from exc


async def _run(args) -> int:
    cfg = _config(
        args,
        realtime=args.realtime,
        view=args.view,
        record_video=args.record,
        record_camera=args.camera_video,
        zip_episode=args.zip,
    )
    if args.json and args.operator == "console":
        raise SystemExit("spingi run: --json prints one JSON object and nothing else: not with --operator console")
    if args.json:
        return await _run_as_json(cfg, args.on_failure)
    return await _run_with_operator(cfg, args.operator, on_failure=args.on_failure, quiet=args.quiet)


async def _run_as_json(cfg: SessionConfig, on_failure: str) -> int:
    """Runs one session and prints its report, `api.RunReport`, as the only thing on standard output. A plan or a
    scene file that is not one is refused before the run, as everywhere: `ok` false, the status and its `errors`,
    and no episode."""
    refused = _refusal(cfg.plan, cfg.scene)
    if refused is not None:
        status, errors = refused
        print(json.dumps({"ok": False, "status": status.lower(), "errors": errors}, indent=2))
        return 1
    run_id = new_run_id()
    log = EventLog(run_id=run_id, path=cfg.runs_dir / run_id / "events.jsonl")
    result = await run_session(cfg, ScriptedHuman(default=on_failure), log=log)
    print(api.RunReport.of(result).model_dump_json(indent=2))
    return 0 if result.ok else 1


async def _run_with_operator(cfg: SessionConfig, operator: str, on_failure: str = "abort", quiet: bool = False) -> int:
    """Runs one session with the operator asked for, prints its summary and returns the exit code."""
    if _refuse_plan(cfg.plan) or _refuse_scene(cfg.scene):
        return 1
    run_id = new_run_id()
    log = EventLog(run_id=run_id, path=cfg.runs_dir / run_id / "events.jsonl")
    if operator == "console":
        from spingi.console import ConsoleHuman, ConsoleReporter

        human = ConsoleHuman()
        if not quiet:
            log.subscribe(ConsoleReporter())
        print("Operator console: Ctrl+C stops the robot.", flush=True)
    else:
        human = ScriptedHuman(default=on_failure)

    result = await run_session(cfg, human, log=log)

    if operator == "auto" and not quiet:
        for event in result.log.events:
            print(event.to_jsonl())
    extra = f" · video: {result.video}" if result.video else ""
    extra += f" · camera video: {result.camera_video}" if result.camera_video else ""
    extra += f" · zip: {result.archive}" if result.archive else ""
    sim_info = f" · {result.sim_time_s:.1f} s simulated" if result.sim_time_s is not None else ""
    summary = f"{result.status.upper()} · {result.steps_completed}/{result.steps_total} steps{sim_info}"
    print(f"\n{summary} · episode: {result.run_dir}{extra}")
    return 0 if result.ok else 1


def _refusal(plan: Path | None, scene: Path | None) -> tuple[str, list[str]] | None:
    """Why a run cannot start: the status it ends with and the lines that say why, or None.

    A plan file that is not a TaskPlan (an unknown key, a value out of range) ends the command as INVALID_PLAN, a
    scene file that is not a scene as INVALID_SCENE (ADR-0028), before a robot is started or a run folder is made.
    A TaskPlan whose steps are wrong for the skills is the executor's to refuse, and its episode records why."""
    try:
        if plan is not None:
            load_plan(plan)
    except PlanError as exc:
        return "INVALID_PLAN", [str(exc)]
    try:
        if scene is not None:
            load_scene(scene)
    except SceneError as exc:
        return "INVALID_SCENE", [str(exc)]
    return None


def _refuse_plan(path: Path) -> bool:
    """Says in one line why a plan file is refused; see `_refusal`."""
    return _say_refused(_refusal(path, None))


def _refuse_scene(path: Path) -> bool:
    """Says in one line why a scene file is refused; see `_refusal`."""
    return _say_refused(_refusal(None, path))


def _say_refused(refused: tuple[str, list[str]] | None) -> bool:
    if refused is not None:
        print(f"\n{refused[0]} · {'; '.join(refused[1])}")
    return refused is not None


def _check(args) -> int:
    scene = api.check_scene(args.scene)
    errors = [f"scene: {error}" for error in scene.errors]
    warnings = list(scene.warnings)
    if scene.valid:
        d = scene.description
        parts = [
            _count(len(d.locations), "location"),
            _count(len(d.obstacles), "obstacle"),
            _count(len(d.objects), "object"),
            _count(len(d.landmarks), "landmark"),
            *(["terrain"] if d.terrain else []),
        ]
        print(f"scene {args.scene}: {', '.join(parts)}")
        if args.plan is not None:
            plan = api.check_plan(args.plan, args.scene, args.robot)
            errors += [e if e.startswith("invalid plan") else f"plan: {e}" for e in plan.errors]
            warnings += plan.warnings
    for error in errors:
        print(f"error: {error}")
    for warning in warnings:
        print(f"warning: {warning.message}")
    counted = f"{_count(len(errors), 'error')}, {_count(len(warnings), 'warning')}"
    if errors:
        print(f"\nINVALID · {counted}")
        return 1
    print(f"\nOK · {counted}")
    return 1 if args.strict and warnings else 0


async def _shift(args) -> int:
    """`spingi shift`: one line per mission and transit as they end, then the summary; or the check, or JSON. A
    shift that listens on standard input also prints its queue at every change."""
    from spingi.console.terminal import safe
    from spingi.feed import EventFeed
    from spingi.shift import PREEMPTED, run_shift
    from spingi.sites import SiteError, seconds
    from spingi.timeline import TimelineError

    if args.check:
        check = api.check_site(args.site)
        if args.json:
            print(check.model_dump_json(indent=2))
        else:
            _print_site_check(args.site, check)
        return 0 if check.valid else 1
    try:
        duration = seconds(args.duration)
    except ValueError as exc:
        raise SystemExit(f"spingi shift: --for {exc}") from exc
    if duration <= 0:
        raise SystemExit("spingi shift: --for a shift lasts a positive time")

    def say(event) -> None:
        d = event.data
        if event.kind == "mission.end" and not args.quiet:
            what = d["mission"] if d["episode"] == "mission" else f"to {d['mission']}"
            status = PREEMPTED if d["reason"] == PREEMPTED else d["status"]
            print(f"[{_clock(d['sim_t'])}] {d['episode']:<7} {what:<16} {status.upper():<8} "
                  f"battery {d['battery_pct']:.0f} %  {d['run']}", flush=True)  # fmt: skip
        elif event.kind == "event.received" and not args.quiet:
            data = " ".join(f"{key}={value}" for key, value in d["data"].items())
            print(f"[{_clock(d['at_s'])}] event   {d['name']:<16} {safe(data)}", flush=True)
        elif event.kind == "event.invalid" and not args.quiet:
            print(f"[{_clock(d['sim_t'])}] event   NOT AN EVENT     {safe(d['reason'])}: {safe(d['line'])}", flush=True)
        elif event.kind == "shift.queue" and feed is not None and not args.quiet:
            running = "nothing"
            if d["running"] is not None:
                name = d["running"]["mission"]
                running = name if d["running"]["episode"] == "mission" else f"to {name}"
            waiting = ", ".join(entry["mission"] for entry in d["waiting"]) or "nothing"
            print(f"[{_clock(d['sim_t'])}] queue   running {running}, waiting {waiting}", flush=True)

    feed = None
    if args.events == LIVE:
        feed = EventFeed()
        feed.read_lines(sys.stdin)
    try:
        report = await run_shift(
            args.site,
            duration,
            mode=args.mode,
            seed=args.seed,
            on_failure=args.on_failure,
            runs_dir=args.runs_dir,
            zip_episodes=args.zip,
            on_event=None if args.json else say,
            stop_button=True,
            events=feed if feed is not None else args.events,
        )
    except (SiteError, TimelineError) as exc:
        status = "invalid_site" if isinstance(exc, SiteError) else "invalid_events"
        if args.json:
            print(json.dumps({"ok": False, "status": status, "errors": exc.errors}, indent=2))
        else:
            print(f"{status.upper()} · {'; '.join(exc.errors)}")
        return 1
    if args.json:
        print(report.model_dump_json(indent=2))
        return 0 if report.ok else 1
    missions = report.started + report.not_started + report.refused
    looked = ""
    if report.events:
        looked = f" · {report.answered}/{len(report.events)} events looked at"
        if report.answered:
            looked += f": median {report.to_look_median_s:.0f} s, p95 {report.to_look_p95_s:.0f} s"
    print(
        f"\n{report.status.upper()} · {report.succeeded}/{missions} missions succeeded"
        f"{f' · {report.interrupted} interrupted' if report.interrupted else ''}"
        f"{f' · {report.refused} refused' if report.refused else ''}"
        f"{f' · {report.not_started} not started' if report.not_started else ''}"
        f"{looked}"
        f" · {report.transits} transits · late at most {report.late_max_s:.0f} s"
        f" · battery at least {report.battery_min_pct:.0f} % (floor {report.floor_pct:g} %)"
        f" · {report.walked_m:.0f} m walked · {_clock(report.ended_s)} simulated in {report.wall_time_s:.0f} s"
        f"{f' · {report.reason}' if report.reason else ''}"
    )
    print(f"report: {Path(report.shift_dir) / 'shift.json'}")
    return 0 if report.ok else 1


def _print_site_check(site: Path, check) -> None:
    if not check.valid:
        for error in check.errors:
            print(f"error: {error}")
        print(f"\nINVALID_SITE · {len(check.errors)} error{'s' if len(check.errors) != 1 else ''}")
        return
    print(f"site {site}: robot {check.robot}, missions begin at '{check.start}', dock '{check.dock}'")
    for name, m in check.missions.items():
        need = f"about {m.need_pct:.0f} % of a charge"
        print(f"  {name:<16} {m.plan_id:<24} {m.steps} steps  {m.walking_m:.1f} m  {need}")
    print("\nOK · the shift can run")


def _clock(seconds: float) -> str:
    """Shift time as h:mm:ss."""
    s = round(seconds)
    return f"{s // 3600}:{s % 3600 // 60:02d}:{s % 60:02d}"


def _mcp(args) -> int:
    """Standard output belongs to the protocol from here on: nothing else may print to it."""
    try:
        from spingi.mcp_server import main as serve
    except ImportError as exc:
        print(f"missing dependency ({exc}); install the mcp extra: pip install 'spingi[mcp]'", file=sys.stderr)
        return 2
    serve(args.root, args.runs_dir)
    return 0


def _count(n: int, what: str) -> str:
    return f"{n} {what}" if n == 1 else f"{n} {what}s"


def _map(args) -> int:
    try:
        drawn = api.scene_map(args.scene, plan=args.plan, out=args.out or Path(f"{args.scene.stem}-map.png"))
    except SceneError as exc:
        for error in exc.errors:
            print(f"error: scene: {error}", file=sys.stderr)
        return 1
    except PlanError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    except (ImportError, RuntimeError) as exc:  # Pillow comes with the sim extra
        print(f"no map: {exc}", file=sys.stderr)
        return 2
    print(f"map: {drawn.path} · {_count(len(drawn.warnings), 'warning')} marked")
    return 0


async def _bench(args) -> int:
    from spingi.bench import bench, format_report

    if _refuse_plan(args.plan) or _refuse_scene(args.scene):
        return 1
    out_dir = args.runs_dir / f"bench-{new_run_id()[2:]}"

    def progress(done: int, total: int, m) -> None:
        mark = "." if m.ok else "x"
        print(mark, end="\n" if done % 50 == 0 or done == total else "", flush=True)

    report, _ = await bench(
        _config(args),
        args.runs,
        on_failure=args.on_failure,
        out_dir=out_dir,
        keep_failed_episodes=args.keep_failed,
        progress=progress,
    )
    print()
    print(format_report(report))
    print(f"\nreport: {out_dir / 'report.json'}")
    return 1 if args.gate and not report.passed else 0


def _export(args) -> int:
    try:
        from spingi.export.lerobot import export_lerobot
    except ImportError as exc:  # pragma: no cover - depends on the environment
        print(f"missing dependency ({exc}); install the export extra: uv sync --extra export", file=sys.stderr)
        return 2
    try:
        info = export_lerobot(args.episodes, args.out, fps=args.fps)
    except ValueError as exc:
        print(f"export failed: {exc}", file=sys.stderr)
        return 2
    print(
        f"LeRobot dataset {info['codebase_version']}: {info['total_episodes']} episodes, "
        f"{info['total_frames']} frames at {info['fps']} Hz → {args.out}"
    )
    return 0


def _llm_planner(model: str | None, robot: str = DEFAULT_ROBOT):
    try:
        from spingi.planner.llm import DEFAULT_MODEL, LLMPlanner
    except ImportError as exc:  # pragma: no cover - depends on the environment
        raise SystemExit(f"missing dependency ({exc}); install the llm extra: uv sync --extra llm") from exc
    profile = get_profile(robot)
    registry = default_registry().subset(profile.capabilities)  # the model never sees skills this robot lacks
    return LLMPlanner(registry, model=model or DEFAULT_MODEL, robot=profile.label)


NO_CREDENTIALS = "no Anthropic credentials: put ANTHROPIC_API_KEY in runtime/.env (see .env.example) or export it"


def _api_call(fn):
    """Runs an LLM call and turns credential and API failures into one readable line."""
    import os

    import anthropic

    if not (os.environ.get("ANTHROPIC_API_KEY") or os.environ.get("ANTHROPIC_AUTH_TOKEN")):
        return None, NO_CREDENTIALS  # checked up front, not inferred from an exception message
    try:
        return fn(), None
    except anthropic.AuthenticationError:
        return None, "the Anthropic API rejected the credentials (401)"
    except anthropic.RateLimitError as exc:
        return None, f"rate limited by the Anthropic API, retry after {exc.response.headers.get('retry-after', '?')} s"
    except anthropic.APIStatusError as exc:
        return None, f"Anthropic API error {exc.status_code}: {exc.message}"
    except anthropic.APIConnectionError:
        return None, "cannot reach the Anthropic API (network)"


def _plan(args) -> int:
    import yaml

    from spingi.planner.llm import PlanningError
    from spingi.scenes import load_routes, load_world

    planner = _llm_planner(args.model, args.robot)
    try:
        result, error = _api_call(lambda: planner.plan(args.request, load_world(args.scene), load_routes(args.scene)))
    except (PlanningError, SceneError) as exc:
        result, error = None, str(exc)
    if result is None:
        print(f"no plan: {error}", file=sys.stderr)
        return 1
    text = yaml.safe_dump(result.plan.model_dump(exclude_defaults=True), sort_keys=False, allow_unicode=True)
    print(f"# planned by {result.model} in {result.attempts} attempt(s)\n{text}")
    out = args.out
    if args.run and out is None:
        out = Path("runs") / f"plan-{result.plan.id}.yaml"
    if out is not None:
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(text, encoding="utf-8")
        print(f"plan written to {out}")
    if args.run:
        if not args.yes and not _confirm(f"Run this plan on the {args.adapter} adapter as {args.robot}? [y/N] "):
            print("not run")
            return 0
        cfg = SessionConfig(plan=out, scene=args.scene, adapter=args.adapter, robot=args.robot)
        return asyncio.run(_run_with_operator(cfg, args.operator))
    return 0


def _confirm(question: str) -> bool:
    """A plan written by a model is shown and confirmed by a person before it moves anything."""
    if not sys.stdin.isatty():
        print("refusing to run a generated plan without confirmation: pass --yes", file=sys.stderr)
        return False
    try:
        return input(question).strip().lower() in ("y", "yes")
    except EOFError:
        return False


def _eval_planner(args) -> int:
    from spingi.planner.evaluate import evaluate, load_cases
    from spingi.scenes import load_routes, load_world

    planner = _llm_planner(args.model)
    cases = load_cases(args.cases)
    _, error = _api_call(lambda: planner.client.models.retrieve(planner.model))  # fail fast before the cases
    if error:
        print(error, file=sys.stderr)
        return 2

    def plan_fn(case):
        scene = resolve_scene(case.scene)
        r = planner.plan(case.request, load_world(scene), load_routes(scene))
        return r.plan, r.attempts

    def progress(r) -> None:
        mark = "ok  " if r.passed else "FAIL"
        print(f"  {mark} {r.id:<22} {r.seconds:>5.1f}s  {r.error or '; '.join(r.differences)}", flush=True)

    print(f"planner {planner.model} on {len(cases)} cases from {args.cases}")
    report = evaluate(cases, plan_fn, default_registry(), planner.model, progress)
    print(f"\n{report.passed}/{report.cases} plans equivalent to the golden ones ({report.pass_rate:.0%})")
    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(report.model_dump_json(indent=2) + "\n", encoding="utf-8")
        print(f"report: {args.out}")
    return 0 if report.pass_rate >= args.min_pass_rate else 1


async def _replay(args) -> int:
    from spingi.replay import replay

    all_same = True
    for episode in args.episodes:
        try:
            report = await replay(episode)
        except PlanError as exc:  # recorded before ADR-0026, with a plan key that was then ignored
            all_same = False
            print(f"{'INVALID':<9} {episode}  {exc}")
            continue
        all_same &= report.same
        mark = "same" if report.same else "DIFFERENT"
        print(f"{mark:<9} {episode}  (recorded {report.recorded_status}, replayed {report.replayed_status})")
        for d in report.differences:
            print(f"          {d}")
    return 0 if all_same else 1


if __name__ == "__main__":
    sys.exit(main())
