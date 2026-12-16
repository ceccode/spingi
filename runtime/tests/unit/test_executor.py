import asyncio

import pytest

from spingi.adapters.fake import FakeAdapter
from spingi.core.human import ScriptedHuman
from spingi.core.plan import Step, TaskPlan
from spingi.core.skill import Skill, SkillResult
from spingi.core.types import Pose2D
from spingi.skills import default_registry
from tests.conftest import out_of_place, world


def three_step_plan() -> TaskPlan:
    return TaskPlan(
        id="three",
        steps=[
            Step(skill="navigate", params={"to": "shelf_A"}),
            Step(skill="say", params={"text": "$navigate.reached"}),
            Step(skill="navigate", params={"to": "workstation_B"}),
        ],
    )


async def test_three_step_plan_runs_on_fake_adapter(make_executor):
    executor, adapter, log = make_executor()
    result = await executor.run(three_step_plan(), world())
    assert result.ok and result.steps_completed == 3
    assert result.final_state.robot.pose == Pose2D(x=6, y=0.5, yaw=0)
    assert log.count("skill.end", outcome="success") == 3
    assert log.find("say")[0].data["text"] == "shelf_A"
    assert log.last.kind == "run.end" and log.last.data["status"] == "success"


async def test_invalid_plan_never_moves_the_robot(make_executor):
    executor, adapter, log = make_executor()
    bad = TaskPlan(id="bad", steps=[Step(skill="navigate", params={"to": "A", "max_speed": 99})])
    result = await executor.run(bad, world())
    assert result.status == "invalid_plan"
    assert not any(name == "walk_to" for name, _ in adapter.calls)
    assert log.count("plan.invalid") == 1


async def test_an_unknown_location_in_the_last_step_ends_the_run_before_the_first(make_executor):
    human = ScriptedHuman(default="retry")
    executor, adapter, log = make_executor(human=human)
    plan = TaskPlan(
        id="patrol",
        steps=[
            Step(skill="navigate", params={"to": "shelf_A"}),
            Step(skill="inspect", params={"target": "shelf_A"}),
            Step(skill="navigate", params={"to": "workstation_b"}),
        ],
    )
    result = await executor.run(plan, world())
    assert result.status == "invalid_plan" and result.steps_completed == 0
    assert result.reason == "step 2 (navigate): unknown location 'workstation_b', did you mean 'workstation_B'?"
    assert log.find("plan.invalid")[0].data["errors"] == [result.reason]
    assert adapter.calls == [] and human.requests == []  # nothing moved, nobody was asked


async def test_precondition_failure_escalates_without_useless_retries(make_executor):
    human = ScriptedHuman(default="abort")
    executor, adapter, log = make_executor(human=human)
    plan = TaskPlan(id="p", steps=[out_of_place(on_failure={"retry": 2, "then": "needs_human"})])
    # The plan is valid but the robot is not at the shelf, so the precondition fails at run time; nothing would
    # change between retries, so the step goes straight to its escalation policy.
    result = await executor.run(plan, world())
    assert result.status == "aborted"
    assert log.count("skill.precondition_failed") == 1 and log.count("step.retry") == 0
    assert log.count("human.request") == 1 and len(human.requests) == 1
    assert adapter.stop_called >= 1


async def test_human_retry_rechecks_the_precondition(make_executor):
    human = ScriptedHuman(responses=["retry", "abort"])
    executor, adapter, log = make_executor(human=human)
    result = await executor.run(TaskPlan(id="p", steps=[out_of_place()]), world())
    assert result.status == "aborted" and log.count("skill.precondition_failed") == 2


def test_zero_or_negative_deadlines_are_rejected():
    import pytest
    from pydantic import ValidationError

    with pytest.raises(ValidationError):
        Step(skill="say", params={"text": "x"}, deadline_s=0)
    with pytest.raises(ValidationError):
        TaskPlan(id="p", steps=[Step(skill="say", params={"text": "x"})], deadline_s=-1)


async def test_human_can_skip_a_failing_step(make_executor):
    executor, adapter, log = make_executor(human=ScriptedHuman(responses=["skip"]))
    plan = TaskPlan(
        id="p",
        steps=[
            out_of_place(),
            Step(skill="say", params={"text": "moving on"}),
        ],
    )
    result = await executor.run(plan, world())
    assert result.ok and result.steps_completed == 2
    assert log.count("step.end", outcome="skipped") == 1


async def test_human_retry_resets_the_attempt_budget(make_executor):
    class Flaky(Skill):
        name, Params = "flaky", default_registry().get("say").Params
        calls = 0

        async def execute(self, params, ctx):
            Flaky.calls += 1
            return SkillResult.success() if Flaky.calls >= 3 else SkillResult.recoverable("not yet")

    registry = default_registry()
    registry.register(Flaky())
    executor, adapter, log = make_executor(human=ScriptedHuman(responses=["retry"]))
    executor.registry = registry
    plan = TaskPlan(id="p", steps=[Step(skill="flaky", params={"text": "x"}, on_failure={"retry": 1})])
    result = await executor.run(plan, world())
    assert result.ok and Flaky.calls == 3
    assert log.count("human.request") == 1


async def test_skip_policy_without_human(make_executor):
    human = ScriptedHuman()
    executor, adapter, log = make_executor(human=human)
    plan = TaskPlan(
        id="p",
        steps=[
            out_of_place(on_failure={"then": "skip"}),
            Step(skill="say", params={"text": "ok"}),
        ],
    )
    result = await executor.run(plan, world())
    assert result.ok and not human.requests and log.count("step.skip") == 1


async def test_deadline_aborts_skill_and_stops_robot(make_executor):
    adapter = FakeAdapter(walk_delay_s=0.3)
    executor, adapter, log = make_executor(adapter=adapter)
    plan = TaskPlan(
        id="p", steps=[Step(skill="navigate", params={"to": "shelf_A"}, deadline_s=0.05, on_failure={"then": "abort"})]
    )
    result = await executor.run(plan, world())
    assert result.status == "aborted"
    assert log.count("skill.deadline") == 1 and adapter.stop_called >= 1


async def test_fatal_outcome_triggers_estop(make_executor):
    class Boom(Skill):
        name, Params = "boom", default_registry().get("say").Params

        async def execute(self, params, ctx):
            return SkillResult.fatal("collision detected")

    registry = default_registry()
    registry.register(Boom())
    executor, adapter, log = make_executor()
    executor.registry = registry
    plan = TaskPlan(
        id="p", steps=[Step(skill="boom", params={"text": "x"}), Step(skill="say", params={"text": "never"})]
    )
    result = await executor.run(plan, world())
    assert result.status == "estop" and adapter.estopped
    assert log.count("safety.estop") == 1 and log.count("say") == 0


async def test_exception_in_skill_becomes_needs_human_not_crash(make_executor):
    class Buggy(Skill):
        name, Params = "buggy", default_registry().get("say").Params

        async def execute(self, params, ctx):
            raise RuntimeError("bug")

    registry = default_registry()
    registry.register(Buggy())
    human = ScriptedHuman(default="abort")
    executor, adapter, log = make_executor(human=human)
    executor.registry = registry
    result = await executor.run(TaskPlan(id="p", steps=[Step(skill="buggy", params={"text": "x"})]), world())
    assert result.status == "aborted" and log.count("skill.exception") == 1 and len(human.requests) == 1


async def test_postcondition_failure_is_recoverable(make_executor):
    # The adapter reports a pose short of the target (as if it had stopped early): the postcondition fails
    class ShortOfTarget(FakeAdapter):
        async def get_pose(self):
            return Pose2D(x=self.pose.x, y=self.pose.y - 1.0, yaw=self.pose.yaw)

    state = world()
    executor, adapter, log = make_executor(adapter=ShortOfTarget())
    plan = TaskPlan(
        id="p", steps=[Step(skill="navigate", params={"to": "shelf_A"}, on_failure={"retry": 1, "then": "abort"})]
    )
    result = await executor.run(plan, state)
    assert result.status == "aborted" and log.count("skill.postcondition_failed") == 2


async def test_human_timeout_aborts(make_executor):
    executor, adapter, log = make_executor(human=ScriptedHuman(never_answers=True), human_timeout_s=0.01)
    plan = TaskPlan(id="p", steps=[out_of_place()])
    result = await executor.run(plan, world())
    assert result.status == "aborted" and log.count("human.timeout") == 1


async def test_run_deadline_stops_between_steps(make_executor):
    t = [0.0]

    def clock():
        t[0] += 100.0
        return t[0]

    executor, adapter, log = make_executor(clock=clock)
    plan = TaskPlan(
        id="p", deadline_s=50, steps=[Step(skill="say", params={"text": "a"}), Step(skill="say", params={"text": "b"})]
    )
    result = await executor.run(plan, world())
    assert result.status == "deadline" and result.steps_completed <= 1


async def test_a_reason_to_stop_between_steps_ends_the_run_there_as_aborted(make_executor):
    """The third reason a run ends before a step (ADR-0035): whoever runs it says so. The step in progress is never
    cut: the run ends after it, with the world as the steps done left it."""
    answers = iter([None, "preempted"])
    executor, adapter, log = make_executor(stop_between_steps=lambda: next(answers))
    result = await executor.run(three_step_plan(), world())
    assert (result.status, result.reason, result.steps_completed) == ("aborted", "preempted", 1)
    assert result.final_state.robot.pose == Pose2D(x=0, y=2, yaw=1.57)  # at shelf_A: the first step was kept
    assert log.count("step.start") == 1 and log.count("say") == 0
    assert log.last.kind == "run.end" and log.last.data["reason"] == "preempted" and adapter.stop_called >= 1


async def test_the_question_is_asked_once_before_every_step_and_not_between_the_tries_of_one(make_executor):
    class ShortOfTarget(FakeAdapter):
        async def get_pose(self):
            return Pose2D(x=self.pose.x, y=self.pose.y - 1.0, yaw=self.pose.yaw)

    asked: list[int] = []
    executor, adapter, log = make_executor(stop_between_steps=lambda: asked.append(log.count("step.start")))
    assert (await executor.run(three_step_plan(), world())).ok
    assert asked == [0, 1, 2]

    asked.clear()
    executor, adapter, log = make_executor(
        adapter=ShortOfTarget(), stop_between_steps=lambda: asked.append(log.count("skill.start"))
    )
    retried = Step(skill="navigate", params={"to": "shelf_A"}, on_failure={"retry": 2, "then": "abort"})
    result = await executor.run(TaskPlan(id="p", steps=[retried]), world())
    assert result.status == "aborted" and log.count("skill.start") == 3 and asked == [0]


async def test_an_estop_or_a_spent_budget_come_before_the_reason_to_stop(make_executor):
    adapter = FakeAdapter()
    await adapter.estop()
    executor, adapter, log = make_executor(adapter=adapter, stop_between_steps=lambda: "preempted")
    result = await executor.run(three_step_plan(), world())
    assert (result.status, result.reason) == ("estop", "robot e-stopped")


@pytest.mark.parametrize("n", range(3))
async def test_runs_are_deterministic_on_fake_adapter(make_executor, n):
    executor, adapter, log = make_executor()
    result = await executor.run(three_step_plan(), world())
    assert result.ok
    assert [e.kind for e in log.events].count("skill.start") == 3
    await asyncio.sleep(0)
