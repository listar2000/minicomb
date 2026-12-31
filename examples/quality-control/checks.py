"""The one check that these pipelines have of their own."""

from asyncio import gather

from minicomb import check
from minicomb.components.quality import hand_in


@check(sees=["task/", "project-tests/"])
async def accepts_the_project_and_the_solution(ws):
    """The project's own tests have to pass before the feature is there, and with the task's own solution."""
    if not await ws.exists("project-tests/test.sh"):
        yield "project-tests/test.sh is missing"
        return
    await ws.write("nothing/solve.sh", "true\n")
    before, solved = await gather(
        hand_in(ws, "nothing", tests="project-tests"), hand_in(ws, "task/solution", tests="project-tests")
    )
    for who, ran in (("the untouched project", before), ("the project with the task's solution", solved)):
        if not ran.passed:
            yield f"project-tests/test.sh gave {who} the reward {ran.reward}, and it has to give 1.\n{ran.printed}"
