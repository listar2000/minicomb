"""What the core suite leaves out about checks and trials for Harbor tasks."""

import json
import os
import shutil
from collections.abc import Callable
from dataclasses import replace

import pytest

from minicomb import Agent, MinicombError, Reject, SettingsError, TransientError, harbor, step, verify
from minicomb.components.harbor import explain_failures, harden, proven
from minicomb.engine.record.parts import Parts
from minicomb.engine.record.record import Record
from minicomb.harbor import Trial, solve
from minicomb.protocols import Usage
from tests.support.fakes import FakeTrialRunner
from tests.support.world import World, read_files, write_files

TASK = {
    "task.toml": 'schema_version = "1.4"\n',
    "instruction.md": "Write the name of a wading bird to bird.txt.\n",
    "environment/Dockerfile": "FROM python:3.12\n",
    "solution/solve.sh": 'cp "$(dirname "$0")/heron.txt" bird.txt\n',
    "solution/heron.txt": "heron\n",
    "tests/test.sh": "grep -q heron bird.txt\n",
}


async def problems_in(world: World, tasks, check) -> list[list[str]]:
    """What a check finds in each of several tasks."""

    @step
    async def pipeline(ws):
        return list((await verify(ws, [check])).problems)

    items = await world.run(pipeline, {f"task-{n}": files for n, files in enumerate(tasks)})
    assert {item.status for item in items.values()} == {"done"}, [item.reason for item in items.values()]
    return [item.value for item in items.values()]


@pytest.mark.parametrize(
    ("change", "told"),
    [
        ({"task.toml": "[agent]\ntimeout = 60\n"}, "agent.timeout"),
        ({"task.toml": '[agent]\ntimeout_sec = "a minute"\n[verifier]\ntimeout_sec = "two"\n'}, "verifier.timeout_sec"),
        ({"task.toml": '[environment]\nos = "windows"\n'}, "tests/test.bat"),
        ({"instruction.md": "\n"}, "instruction.md"),
    ],
    ids=["unknown key", "wrong types", "other system", "empty instruction"],
)
async def test_valid_finds_what_harbor_ignores_or_refuses(world, change, told):
    pytest.importorskip("harbor")

    changed = {**TASK, **change}
    good, bad, again = await problems_in(world, [TASK, changed, changed], harbor.valid)

    assert good == []
    assert told in " ".join(bad)
    assert bad == again, "`patience` has to see that a problem repeats"


async def test_valid_finds_a_link_that_leads_out_of_the_task(world, tmp_path):
    write_files(tmp_path, TASK)
    (tmp_path / "environment" / "birds").symlink_to("/workspace/birds")
    (tmp_path / "tests" / "answer.txt").symlink_to("../solution/heron.txt")

    @step
    async def pipeline(ws):
        await ws.copy(tmp_path, "task")
        return list((await verify(ws, [harbor.valid.at("task")])).problems)

    item = await world.run_one(pipeline)

    [problem] = item.value
    assert "environment/birds" in problem


@pytest.mark.parametrize("wrong", ["typo.sh", ["typo.sh", "wrong/"]])
def test_proven_groups_all_the_solutions_after_valid(wrong):
    first, group = proven("task", wrong=wrong)
    assert (first.name, first.sees) == ("valid", ("task/",))
    assert isinstance(group, tuple)
    names = ["typo.sh"] if isinstance(wrong, str) else wrong
    assert [(check.name, check.sees) for check in group] == [
        ("oracle_passes", ("task/",)),
        ("noop_fails", ("task/",)),
        *(("solution_fails", (name, "task")) for name in names),
    ]


async def test_explain_failures_shows_only_the_task_and_failed_trials_and_leaves_no_files(world):
    task = {"quiz/instruction.md": "Add.", "quiz/solution/solve.sh": "echo 4", "quiz/tests/test.sh": "check 4"}
    files = {**task, "notes.md": "Too hard.", "failures.json": "old"}
    question = "Did the solver give an answer? If so, where did the calculation go wrong?"
    causes = {"wrong": "Wrong answer.", "missing": "No answer."}
    answer = {
        "trial-2": {"cause": "wrong", "why": "The solver subtracted."},
        "trial-4": {"cause": "missing", "why": "The solver gave no answer."},
    }

    def judge(reply):
        if reply.number == 1:
            assert question in reply.message
            assert all(meaning in reply.message for meaning in causes.values())
            assert read_files(reply.folder) == task
            assert read_files(reply.reading) == {"trial-2/reward.txt": "0.5", "trial-4/reward.txt": "0.0"}
            reply.write("failures.json", json.dumps({"trial-2": answer["trial-2"]}))
        elif reply.number == 2:
            unknown = {**answer["trial-2"], "cause": "work"}
            reply.write("failures.json", json.dumps({**answer, "trial-2": unknown}))
        else:
            reply.write("failures.json", json.dumps(answer))

    world.agent("judge", judge)
    world.agent("solver")
    world.trials([1.0, 0.5, None, 0.0])

    async def use(ws):
        trials = await solve(ws.at("quiz"), Agent("solver"), times=4, allow_fewer=True)
        why = await explain_failures(ws, trials, Agent("judge"), task="quiz", question=question, causes=causes)
        assert why == answer

    assert (await world.in_step(use, files)).files == files


async def test_explain_failures_skips_the_judge_when_no_valid_trial_failed(world):
    world.agent("judge", lambda reply: reply.write("failures.json", "{}"))
    world.agent("solver")
    world.trials([None, 1.0])

    async def use(ws):
        trials = await solve(ws.at("task"), Agent("solver"), times=2, allow_fewer=True)
        assert await explain_failures(ws, trials, Agent("judge")) == {}

    await world.in_step(use, {"task/instruction.md": "Add."})
    assert not world.replies("judge")


@pytest.mark.parametrize(("task", "instruction"), [("quiz", "quiz/instruction.md"), (".", "instruction.md")])
async def test_harden_revises_an_easy_task_then_an_unfair_one(world, task, instruction):
    fault = "The tests demand a sum but the instruction asks for a product."

    def judge(reply):
        if reply.read(instruction) == "Multiply.":
            cause, why = "task", fault
        else:
            cause, why = "work", "The solver subtracted."
        reply.write("failures.json", json.dumps({"trial-2": {"cause": cause, "why": why}}))

    world.agent("solver")
    world.agent("judge", judge)
    world.trials([1, None, 1, 1, 0, None, 0, 1])

    async def revise(ws, reminder, now):
        if now.number == 1:
            assert now.why == {} and "2" in reminder and "3" not in reminder
            await ws.write(instruction, "Multiply.")
        else:
            assert fault in reminder and "trial-2" in reminder
            await ws.write(instruction, "Add the fractions.")

    async def use(ws):
        end = await harden(ws, Agent("solver"), revise, judge=Agent("judge"), task=task, times=2, rounds=4)
        assert end.number == 3 and end.why["trial-2"]["cause"] == "work"

    item = await world.in_step(use, {instruction: "Add."})
    assert item.files == {instruction: "Add the fractions."}


async def test_relaxing_the_pass_limit_in_the_last_round_reuses_the_trials(world):
    world.agent("solver")
    world.trials([1, 1, 0, 1, 1, 0])

    async def revise(ws, reminder, now):
        assert not now.is_last
        assert now.why is None and reminder == "Too many passes."
        await ws.write("task/instruction.md", "Add the fractions.")

    @step
    async def pipeline(ws):
        end = await harden(
            ws, Agent("solver"), revise, until=until, remind=lambda now: "Too many passes.", times=3, rounds=2
        )
        return end.number

    def strict(now):
        return now.trials.passes <= 1

    async def mistaken(now):
        return strict(now)

    files = {"task/instruction.md": "Add."}
    for rule in (mistaken, lambda now: now.trials.passes):
        until = rule
        failed = await world.run_one(pipeline, files)
        assert failed.status == "failed" and "TypeError" in failed.reason and "until" in failed.reason

    until = strict
    first = await world.run_one(pipeline, files)
    assert first.status == "rejected" and first.problems == ["Too many passes."]

    def milder(now):
        return strict(now) or (now.is_last and now.trials.passes <= 2)

    until = milder
    second = await world.run_one(pipeline, files, rejected=True)
    assert second.value == 2, second.reason
    assert len(world.trial_runs) == 6


@pytest.mark.parametrize("outcome", ["keep", "reject", "invalid"])
async def test_only_a_tried_variant_can_come_back_from_the_judge(world, outcome):
    world.agent("solver")
    world.trials([None, None] if outcome == "invalid" else [1, 1, 1, 0, 0, 0])

    async def variant(ws):
        await ws.copy("choice", "task/instruction.md")
        return await solve(ws.at("task"), Agent("solver"), times=2, allow_fewer=True)

    async def judge(ws, now):
        assert now.trials.valid and now.why is None
        await ws.write("choice", f"Variant {now.number + 1}")
        await ws.write("task/instruction.md", "Untested")
        if now.number == 2:
            return {"trial-1": {"cause": "work", "why": "The other trial is unexplained."}}
        return {
            trial.folder.name: {"cause": "work", "why": "Wrong sum."} for trial in now.trials.trials if not trial.passed
        }

    async def use(ws):
        if outcome == "keep":
            end = await harden(ws, variant, None, judge=judge, otherwise=lambda now: now.before, times=1)
            assert end.number == 2 and await end.task.read("choice") == "Variant 2"
        elif outcome == "invalid":
            with pytest.raises(MinicombError, match="valid trial"):
                await harden(ws, variant, None, judge=judge)
        else:
            with pytest.raises(Reject) as caught:
                await harden(ws, variant, None, judge=judge)
            assert await caught.value.version.read("task/instruction.md") == "Variant 3"
            [reminder] = caught.value.problems
            assert reminder and "0" not in reminder

    files = {"choice": "Variant 1", "task/instruction.md": "Original"}
    item = await world.in_step(use, files)
    assert item.files == ({**files, "task/instruction.md": "Variant 2"} if outcome == "keep" else files)


async def test_a_wrong_solution_in_a_folder_gets_no_files_of_the_real_one(world):
    solutions = []

    def trial(run):
        solutions.append({path.name for path in (run.task / "solution").iterdir()})
        return 0.0

    world.trials(trial)
    wrong = {**TASK, "wrong/solve.sh": "cp /solution/heron.txt bird.txt\n"}
    await problems_in(world, [wrong], harbor.solution_fails("wrong"))

    assert solutions == [{"solve.sh"}]


async def test_a_problem_shows_the_ends_of_a_few_logs_and_not_a_file_that_a_link_leads_to(world, tmp_path):
    (tmp_path / "private.txt").write_text("a private note")

    def trial(run):
        printed = {"verifier/test-stdout.txt": "installing\n" * 10_000 + "1 failed: no wading bird"}
        logs = {f"verifier/{n:02}.log": f"line {n:02}" for n in range(30)}
        write_files(run.folder, {**printed, **logs, "agent/oracle.txt": tmp_path / "private.txt"})
        return 0.0

    world.trials(trial)
    [[problem]] = await problems_in(world, [TASK], harbor.oracle_passes)

    assert "no wading bird" in problem and len(problem) < 10_000
    assert (problem.count("line "), "21 more files" in problem) == (9, True)
    assert "a private note" not in problem


async def test_an_agent_finds_a_summary_of_the_trials_beside_their_files(world):
    def trial(run):
        if run.number == 3:
            return None
        fault = {"exception_type": "AgentTimeoutError", "exception_message": f"too slow in trial {run.number}"}
        if run.number == 1:
            files = {"verifier/test-stdout.txt": "output 1", "verifier/pytest.log": "log 1"}
            files["result.json"] = {"exception_info": fault, "step_results": None}
        else:
            files = {"steps/build/verifier/test-stdout.txt": "output 2"}
            files["result.json"] = {"exception_info": None, "step_results": [{"exception_info": fault}]}
        write_files(run.folder, files)
        return float(run.number == 2)

    world.agent("solver")
    world.trials(trial)

    @step
    async def pipeline(ws):
        trials = await solve(ws, Agent("solver"), times=3, allow_fewer=True)
        return (await trials.logs.read("summary.md")).split("\n## ")

    summary, failed, passed, invalid = (await world.run_one(pipeline, TASK)).value

    assert "1 of 3 trials passed" in summary
    assert all(text in failed for text in ["trial-1", "failed", "AgentTimeoutError: too slow", "output 1", "log 1"])
    assert all(text in passed for text in ["trial-2", "passed", "too slow in trial 2", "steps/build", "output 2"])
    assert all(text in invalid for text in ["trial-3", "no reward", "the trial's sandbox died"])


def lock(logs):
    for path in logs.iterdir():  # The folder of each `solve`, which is what a saved one is reused from.
        path.chmod(0)


@pytest.mark.parametrize(
    "lose",
    [shutil.rmtree, pytest.param(lock, marks=pytest.mark.skipif(os.geteuid() == 0, reason="root may read every file"))],
)
async def test_a_saved_solve_stores_its_trials_once_and_runs_again_without_them(world, lose):
    world.agent("solver")
    world.trials([1.0])
    told = []

    @step
    async def pipeline(ws):
        trials = await solve(ws, Agent("solver"), times=1)
        told.append(await trials.logs.read(f"{trials.trials[0].folder}/reward.txt"))
        assert len(told) == 3, "the first two runs stop here"

    await world.run_one(pipeline, TASK)
    kept = {path.relative_to(world.out).as_posix(): path.stat().st_ino for path in world.out.rglob("reward.txt")}
    world.records = world.records.rename(world.folder / "moved")
    await world.run_one(pipeline, TASK)

    folder = "item/services/harbor/solver-1"
    assert kept.keys() == {f"{folder}/jobs/from-1/fake-1/reward.txt", f"{folder}/trial-1/reward.txt"}
    assert len({*kept.values()}) == 1, "two names of one file"
    assert (told, len(world.trial_runs)) == (["1.0", "1.0"], 1)

    lose(world.out / "item/services/harbor")
    world.trials([0.0])
    item = await world.run_one(pipeline, TASK)

    assert item.status == "done", item.reason
    assert told[2] == "0.0"


async def test_trials_that_the_platform_spoiled_run_again_and_the_others_stay_in_the_record(world):
    world.agent("solver")

    def trial(run):
        if run.number == 1:
            raise TransientError("the platform is full")
        return 1.0 if run.number > 2 else None

    world.trials(trial)

    @step
    async def pipeline(ws):
        trials = await solve(ws, Agent("solver"), times=1, replacements=1)
        return [trial.reward for trial in trials.trials]

    item = await world.run_one(pipeline, TASK)

    assert item.value == [None, 1.0], item.reason
    folder = world.out / "item/services/harbor/solver-1/jobs"
    assert {path.relative_to(folder).as_posix(): path.read_text() for path in folder.rglob("reward.txt")} == {
        "from-1/fake-2/reward.txt": "None",
        "from-2/fake-3/reward.txt": "1.0",
    }


async def test_a_person_sees_how_many_of_several_trials_have_ended(world, monkeypatch):
    run = FakeTrialRunner.run

    async def tell_and_run(self, *arguments, on_ended, **named):
        on_ended(1)
        return await run(self, *arguments, **named)

    monkeypatch.setattr(FakeTrialRunner, "run", tell_and_run)
    world.agent("solver")
    world.trials([1.0, None, 0.0])

    @step
    async def pipeline(ws):
        await solve(ws, Agent("solver"), times=2, replacements=1)

    await world.run_one(pipeline, TASK)

    told = [event.data["text"] for event in Record(world.out).events() if event.kind == "service_told"]
    ended = ["1 of 2 trials ended", "1 of 1 trials passed, 1 invalid"]
    assert told == [*ended, "3 of 3 trials ended", "1 of 2 trials passed, 1 invalid"]


def change_trials(monkeypatch, change: Callable[[Trial], Trial]) -> None:
    """Let the trial runner return what `change` makes of each trial."""
    run = FakeTrialRunner.run

    async def run_and_change(self, *arguments, **named):
        return [change(trial) for trial in await run(self, *arguments, **named)]

    monkeypatch.setattr(FakeTrialRunner, "run", run_and_change)


def let_trials_spend(monkeypatch, *usages: Usage | None) -> None:
    """Say what each trial spent, in order."""
    left = list(usages)
    change_trials(monkeypatch, lambda trial: replace(trial, usage=left.pop(0)))


async def test_a_trial_that_fails_the_same_way_again_gives_the_same_problem(world, monkeypatch):
    change_trials(monkeypatch, lambda trial: replace(trial, error=f"no file at {trial.folder}/verifier/reward.txt"))
    world.trials([None, None])

    first, second = await problems_in(world, [TASK, TASK], harbor.oracle_passes)

    assert "no file at verifier/reward.txt" in first[0]
    assert first == second, "`patience` has to see that a problem repeats"


async def test_what_a_solver_spent_is_in_the_cost_of_the_run_once(world, monkeypatch):
    let_trials_spend(monkeypatch, None, Usage(100, 10, 0.5), Usage(200, 20, 0.25), Usage(300, 30, 0.25))
    judged = (("gpt", Usage(10, 1, 0.125)),)
    change_trials(monkeypatch, lambda trial: replace(trial, judged=judged))
    world.agent("solver")
    world.trials([1.0, 1.0, None, 0.0])
    runs = []

    @step
    async def pipeline(ws):
        await solve(ws, None, times=1)
        await solve(ws, Agent("solver"), times=2, replacements=1)
        runs.append(1)
        assert len(runs) == 2, "the first run stops here"

    for status in ("failed", "done"):
        assert (await world.run_one(pipeline, TASK)).status == status
        assert (world.state.tokens, world.state.cost_usd) == (704, 1.5), "with the judges in the tests"
        assert not world.state.some_cost_unknown, "the task's own solution costs nothing"
    spent_by = Parts("item", Record(world.out).events()).spent_by
    assert {name: spent.cost_usd for name, spent in spent_by.items()} == {"solver": 1.0, "harbor": 0.5}


async def test_trials_that_were_counted_before_an_interruption_add_no_cost(world, monkeypatch):
    class Finished(FakeTrialRunner):
        """It has all its trials already when it is asked again."""

        ran = ()

        async def run(self, *args, **options):
            self.ran = self.ran or await super().run(*args, **options)
            return self.ran

    broken = [TransientError("the disk is full")]

    async def keep(*args):
        if broken:
            raise broken.pop()
        return await kept(*args)

    kept = harbor._keep
    monkeypatch.setattr(harbor, "_keep", keep)
    monkeypatch.setattr(harbor, "_runner_class", lambda: Finished)
    let_trials_spend(monkeypatch, Usage(100, 10, 0.5), Usage(100, 10, 0.5))
    world.agent("solver")
    world.trials([1.0, 1.0])

    @step
    async def pipeline(ws):
        await solve(ws, Agent("solver"), times=2)

    item = await world.run_one(pipeline, TASK)

    assert item.status == "done", item.reason
    assert (world.state.cost_usd, world.state.some_cost_unknown) == (1.0, False)


async def test_trials_that_start_anew_leave_no_replacement_of_an_earlier_start(world):
    world.agent("solver")
    stopped = TransientError("the platform is full")
    rewards = [1.0, None, None]
    world.trials(lambda _: rewards.pop(0) if rewards else stopped)

    @step
    async def pipeline(ws):
        ran = await solve(ws, Agent("solver"), times=2, replacements=2)
        return sorted({path.split("/")[0] for path in await ran.logs.files("trial-*/**")})

    assert (await world.run_one(pipeline, TASK)).status == "failed"
    assert list(world.out.glob("item/services/harbor/*/trial-3"))
    rewards += [1.0, 1.0]

    item = await world.run_one(pipeline, TASK)
    assert item.value == ["trial-1", "trial-2"], item.reason


@pytest.mark.parametrize(
    ("spent", "rewards"),
    [
        ([None, Usage(100, 10, 0.5)], [1.0, 1.0]),
        ([Usage(100, 10, None), Usage(100, 10, 0.5)], [1.0, 1.0]),
        ([Usage(100, 10, 0.5), Usage(100, 10, 0)], [TransientError("the platform is full"), 1.0, 1.0, 1.0]),
    ],
    ids=["nothing known", "cost unknown", "cut off"],
)
async def test_a_trial_with_an_unknown_cost_makes_the_cost_of_the_run_incomplete(world, monkeypatch, spent, rewards):
    let_trials_spend(monkeypatch, *spent)
    world.agent("solver", model="solver/claude-opus-5.5")  # It has a public price, which must not count.
    world.trials(rewards)

    @step
    async def pipeline(ws):
        await solve(ws, Agent("solver"), times=2)

    item = await world.run_one(pipeline, TASK)

    assert item.status == "done", item.reason
    assert world.state.cost_usd == 0.5
    assert world.state.some_cost_unknown


async def test_an_agent_is_run_only_by_what_its_table_names(world):
    world.agent("writer", ["Done."])
    world.agent("solver")

    @step
    async def pipeline(ws):
        with pytest.raises(SettingsError, match=r'agent\.writer: its table needs `service = "harbor"`'):
            await solve(ws, Agent("writer"), times=1)
        with pytest.raises(SettingsError, match=r"agent\.solver: only harbor can run it"):
            await Agent("solver").work(ws, "Write it.")

    item = await world.run_one(pipeline, TASK)
    assert item.status == "done", item.reason
