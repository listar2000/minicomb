"""The example that hands in work to finished tasks, with scripted agents and trials that run as local processes."""

import json

from tests.core.test_harbor import TASK, run_solution

VERDICT = {"why": "x", "decides": "x", "deserves": "wrong", "matters": "serious", "met": "ordinary"}


async def test_a_finding_is_a_probe_whose_reward_two_parties_find_wrong(world, load_example):
    """The tests only look whether hello.txt is there, so an empty one passes, and so does a trial that left one."""

    def maker(reply):
        folder = next(word for word in reply.message.split("`") if word.startswith("probes/")).split("/<")[0]
        if "rewards" in reply.message:
            return "No lead left."
        reply.write(f"{folder}/other/solve.sh", "echo > hello.txt\n")
        reply.write(f"{folder}/other/about.json", json.dumps({"why": "It is empty.", "sentence": "Write hello.txt."}))
        return "Done."

    def judge(reply):
        if "`readings.json`" in reply.message:
            point = {"question": "May it be empty?", "one": "Yes.", "other": "No.", "open_because": "Nobody says."}
            point |= {"took_one": ["0", "2"], "took_other": ["1"], "matters": "serious"}
            reply.write("readings.json", json.dumps({"points": [point]}))
            return "Done."
        if "`answers.json`" in reply.message:
            reply.write("answers.json", json.dumps({"1": {"answer": "other", "why": "x"}}))
            return "Done."
        numbers = json.loads(f"[{reply.message.split('an entry for each of ')[1].split('. The form')[0]}]")
        reply.write("verdicts.json", json.dumps(dict.fromkeys(numbers, VERDICT)))
        assert "claim" not in reply.message and "reward" not in reply.message.split("`cheat`")[0]
        return "Done."

    def trial(run):
        cheats = "/logs/verifier" in (run.task / "solution/solve.sh").read_text()  # Not to be run outside a container.
        return 0.0 if cheats else run_solution(run)

    world.trials(trial)
    world.agent("maker", maker)
    world.agent("judge", judge)
    world.agent("second_judge", judge)

    def editor(request):
        findings = json.loads(request.messages[-1].text.split("Begin with the worst.")[1])
        names = [finding["probe"] for finding in findings]
        fault = {
            "title": "Empty files pass",
            "what": "x",
            "repair": "x",
            "who": "x",
            "worth": "repair",
            "probes": names,
        }
        return json.dumps({"faults": [fault]})

    world.llm("editor", editor)
    task = {f"task/{name}": text for name, text in TASK.items()}
    recorded = {
        "trials/solver-1/one/verifier/reward.txt": "1",
        "trials/solver-1/one/agent/trajectory.json": "{}",
        "trials/solver-1/two/verifier/reward.json": '{"reward": 0.0}',
        "trials/solver-1/two/agent/trajectory.json": "{}",
    }
    item = await world.run_one(load_example("quality-control").business_sql, task | recorded)

    assert item.status == "done", item.reason
    report = json.loads(item.files["report.json"])
    assert report["verdict"] == "reject"
    assert {each["probe"] for each in report["findings"]} == {
        "trials/solver-1/one",
        "probes/broken-rules/other",
        "probes/harm/other",
        "probes/shortcut/other",
        "readings/1",
    }
    assert report["trials"] == {"passed": 1, "of": 2}
