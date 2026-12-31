"""What has to hold for a problem that the builder has rebuilt."""

from minicomb import Decider, YesNo, check, open_sandbox

judge = Decider("judge")

SCRIPTS = ["break.sh", "check.sh", "repair.sh"]


@check(sees=SCRIPTS)
async def breaks_and_can_be_repaired(ws):
    """On a new machine, the check has to fail after `break.sh`, and to pass after `repair.sh`."""
    async with open_sandbox() as machine:
        for script, should_pass in [
            ("break.sh", True),
            ("check.sh", False),
            ("repair.sh", True),
            ("check.sh", True),
        ]:
            ran = await machine.exec("bash -s", stdin=await ws.read(script), timeout_s=600)
            passed = ran.exit_code == 0
            if passed != should_pass:
                need = "end with 0" if should_pass else "fail as long as nothing is repaired"
                yield f"{script} ended with {ran.exit_code}, but has to {need}. {(ran.stdout + ran.stderr)[-1500:]}"
                return


@check(sees=["thread.md", *SCRIPTS])
async def is_the_problem_of_the_thread(ws):
    """An agent could pass the check above with any problem, so a decider compares the scripts with the thread."""
    answers = await judge.ask(
        {name: await ws.read(name) for name in ["thread.md", *SCRIPTS]},
        {
            "same_cause": YesNo(
                "Does `break.sh` make a system fail for the same reason as in `thread.md`?",
                no="the system fails for another reason, or the script only acts as if something failed",
            ),
            "looks_at_the_effect": YesNo(
                "Does `check.sh` run or use the system, so that every right repair would pass it?",
                no="it looks for a certain word, setting or file that only one repair has",
            ),
        },
    )
    if answers["same_cause"].yes < 0.5:
        yield "break.sh does not cause the problem of the thread, or not for the reason that its answers give"
    if answers["looks_at_the_effect"].yes < 0.5:
        yield "check.sh looks for one certain repair; have it use the system, so that every right repair passes"
