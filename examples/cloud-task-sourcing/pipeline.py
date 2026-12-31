"""Turn a question about how a system fails into the idea for a programming task on an emulated cloud."""

from pathlib import Path

from checks import each_quote_is_in_its_source, only_uses_what_works

from minicomb import Agent, Reject, Rubric, json_matches, step

HERE = Path(__file__).parent
MADE = ["idea.json", "README.md", "sources/"]

researcher = Agent("researcher")

worth_building = Rubric(
    Agent("judge"),
    {
        "clear": "README.md agrees with idea.json, and someone new to this failure can follow it from cause to damage.",
        # `idea.json` has `open_questions` at the top level and `first_fix` under `task`.
        "true": "Each quote says what its step says. Whatever the sources leave open is in `open_questions`.",
        "hard": "A good engineer might really try `first_fix`, and the idea shows the moment at which it fails.",
        "buildable": "A colleague could build the task from idea.json alone, with the services in emulator.json.",
        "gradable": "From what the services hold at the end, a script can tell a right solution from `first_fix`.",
    },
    name="worth_building",
    points=4,
    minimum_each=2,
    minimum_total=14,
    sees=[*MADE, "seed.json", "emulator.json"],
)


@step(input="seed.json", writes=MADE)
async def find_task(ws) -> dict:
    seed = await ws.json("seed.json")
    if not seed.get("question") or not seed.get("links"):
        raise Reject("seed.json needs a question, and links to start from")
    await ws.copy(HERE / "emulator.json")
    await ws.copy(HERE / "idea.schema.json")

    work = await researcher.work(
        ws,
        (HERE / "research.md").read_text(),
        writes=MADE,
        until=[
            json_matches("idea.json", await ws.json("idea.schema.json")),
            each_quote_is_in_its_source,
            only_uses_what_works,
            worth_building,
        ],
    )
    return {"task": (await ws.json("idea.json"))["task"]["title"], "attempts": work.attempts}
