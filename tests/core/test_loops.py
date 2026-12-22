"""Loops: `agent.work` from the first turn to the last, and what the agent can see and change."""

import asyncio

import pytest

from minicomb import LLM, Agent, MinicombError, Reject, TransientError, check, step
from minicomb.protocols import WORKSPACE, CompletionRequest, Message, Turn


class OwnLoop:
    """A harness and its only chat. It asks the endpoint itself, edits a file, and asks again."""

    async def open(self, sandbox, agent, endpoint):
        self._sandbox, self._model, self._endpoint = sandbox, agent.model, endpoint
        return self

    async def turn(self, message, *, on_event):
        request = CompletionRequest(self._model, (Message("user", message),))
        await self._endpoint.complete(request)
        await self._sandbox.exec("echo Rain. >> draft.md", cwd=WORKSPACE)
        return Turn((await self._endpoint.complete(request)).text)

    async def close(self):
        pass


async def test_problems_go_back_to_the_agent_in_the_same_chat(world):
    @check
    def names_the_river(ws):
        if "Elbe" not in ws.read("draft.md"):
            yield "draft.md never names the river, which is the Elbe"

    @step
    async def pipeline(ws):
        work = await Agent("writer").work(ws, "Describe the river in draft.md.", until=[names_the_river])
        return {"attempts": work.attempts, "text": work.text}

    def writer(turn):
        turn.write("draft.md", "It is long." if turn.number == 1 else "The Elbe is long.")
        return f"Reply {turn.number}"

    world.agent("writer", writer)
    item = await world.run_one(pipeline)

    assert item.value == {"attempts": 2, "text": "Reply 2"}, item.reason
    assert item.files == {"draft.md": "The Elbe is long."}
    first, second = world.turns("writer")
    assert "Describe the river in draft.md." in first.message
    assert "draft.md never names the river, which is the Elbe" in second.message
    assert (first.chat, second.chat) == (1, 1)


async def test_everything_an_agent_does_to_the_folder_reaches_the_workspace(world):
    @check
    def runs(ws):
        if not (ws.path / "tool.sh").stat().st_mode & 0o100:
            yield "tool.sh is not executable"

    @step
    async def pipeline(ws):
        await Agent("writer").work(ws, "Tidy up.", until=[runs])
        return ws.files()

    def writer(turn):
        assert turn.read("deep/old.md") == "Old."
        (turn.folder / "deep/old.md").unlink()
        (turn.folder / "data.bin").write_bytes(b"\x00\xff")
        turn.write("tool.sh", "true")
        (turn.folder / "tool.sh").chmod(0o755)

    world.agent("writer", writer)
    item = await world.run_one(pipeline, {"deep/old.md": "Old.", "kept.md": "Kept."})

    assert item.value == ["data.bin", "kept.md", "tool.sh"], item.reason


async def test_a_file_the_agent_did_not_make_is_a_problem_found_before_any_check(world):
    judged = []

    @check
    def good(ws):
        judged.append(ws.files())

    @step
    async def pipeline(ws):
        await Agent("writer").work(ws, "Write.", makes=["draft.md", "charts/"], until=[good])

    def writer(turn):
        turn.write("draft.md", "Draft.")
        if turn.number == 2:
            turn.write("charts/one.svg", "<svg/>")

    world.agent("writer", writer)
    item = await world.run_one(pipeline)

    assert item.status == "done"
    assert judged == [["charts/one.svg", "draft.md"]]
    second = world.turns("writer")[1].message
    assert "charts/" in second
    assert "draft.md" not in second


async def test_the_last_attempt_is_rejected_with_its_problems_and_its_files(world):
    @check
    def short(ws):
        yield f"{ws.read('draft.md')} is too long"

    @step
    async def pipeline(ws):
        with pytest.raises(Reject) as rejection:
            await Agent("writer").work(ws, "Write.", until=[short])
        assert rejection.value.workspace.read("draft.md") == "Draft 2"
        assert ws.files() == ["input.md"], "a rejected loop leaves the workspace as it was"
        await Agent("writer").work(ws, "Write.", until=[short], attempts=1)

    def writer(turn):
        turn.write("draft.md", f"Draft {turn.number}")
        (turn.folder / "input.md").unlink(missing_ok=True)

    world.limits["attempts"] = 2
    world.agent("writer", writer)
    item = await world.run_one(pipeline, {"input.md": "Input."})

    assert item.status == "rejected", item.reason
    assert item.problems == ["Draft 1 is too long"]
    assert [(turn.chat, turn.number) for turn in world.turns("writer")] == [(1, 1), (1, 2), (2, 1)]


async def test_patience_ends_a_loop_that_keeps_finding_the_same_problems(world):
    @check
    def good(ws):
        yield ws.read("problem.txt")

    @step
    async def pipeline(ws):
        await Agent("writer").work(ws, "Write.", until=[good], attempts=9, patience=2)

    problems = ["too long", "too short", "too long", "too long", "too vague"]
    world.agent("writer", lambda turn: turn.write("problem.txt", problems[turn.number - 1]))
    item = await world.run_one(pipeline)

    assert item.status == "rejected"
    assert len(world.turns("writer")) == 4


async def test_check_first_skips_an_agent_that_has_nothing_to_do(world):
    @check
    def has_draft(ws):
        ws.read("draft.md")

    @step
    async def pipeline(ws):
        work = await Agent("writer").work(ws, "Write draft.md.", until=[has_draft], check_first=True)
        return work.attempts

    world.agent("writer", lambda turn: turn.write("draft.md", "Draft."))
    items = await world.run(pipeline, {"ready": {"draft.md": "Here."}, "empty": {}})

    assert (items["ready"].value, items["empty"].value) == (0, 1)
    (turn,) = world.turns("writer")
    assert "Write draft.md." in turn.message
    assert turn.message.count("draft.md") > 1, "the first message carries the problems too"


async def test_reading_is_beside_the_workspace_and_nothing_written_there_is_kept(world, tmp_path):
    (tmp_path / "guide").mkdir()
    (tmp_path / "guide/style.md").write_text("Be brief.")

    @step
    async def pipeline(ws):
        logs = ws.fork()
        logs.write("one.log", "Line 3 is wrong.")
        await Agent("writer").work(ws, "Write.", reading={"logs": logs, "guide": tmp_path / "guide"})
        return logs.files()

    def writer(turn):
        turn.write(
            "draft.md", (turn.reading / "logs/one.log").read_text() + (turn.reading / "guide/style.md").read_text()
        )
        (turn.reading / "logs/mine.log").write_text("Mine.")
        (turn.reading / "guide/style.md").write_text("Be long.")

    world.agent("writer", writer)
    item = await world.run_one(pipeline)

    assert item.value == ["one.log"], item.reason
    assert item.files == {"draft.md": "Line 3 is wrong.Be brief."}
    assert (tmp_path / "guide/style.md").read_text() == "Be brief."


async def test_a_transient_error_is_retried_and_uses_no_attempt(world):
    @check
    def has_draft(ws):
        ws.read("draft.md")

    @step
    async def pipeline(ws):
        await LLM("editor").ask("Shall we start?")
        return (await Agent("writer").work(ws, "Write.", until=[has_draft], attempts=1)).attempts

    def writer(turn):
        if len(world.turns("writer")) < 3:
            raise TransientError("the endpoint is overloaded")
        turn.write("draft.md", "Draft.")

    world.agent("writer", writer)
    world.llm("editor", [TransientError("rate limited"), "Yes."])
    world.sandbox_errors.append(TransientError("no machine is free"))
    item = await world.run_one(pipeline)

    assert item.value == 1, item.reason
    turns = world.turns("writer")
    assert len(turns) == 3
    assert len({(turn.chat, turn.message) for turn in turns}) == 1, "the same message goes to the same chat"


async def test_a_retried_completion_does_not_repeat_the_turn_so_far(world):
    @step
    async def pipeline(ws):
        await Agent("writer").work(ws, "Write one line in draft.md.")

    world.agent("writer", harness=f"{__name__}:OwnLoop", model="model/1")
    world.llm("model", ["Rain it is.", TransientError("overloaded"), "Done."])
    item = await world.run_one(pipeline)

    assert item.files == {"draft.md": "Rain.\n"}, item.reason
    assert len(world.requests("model")) == 3


async def test_a_turn_that_takes_too_long_is_stopped_and_what_it_left_is_checked(world):
    @check
    def finished(ws):
        if not ws.read("draft.md").endswith("The end."):
            yield "draft.md has no end"

    @step
    async def pipeline(ws):
        work = await Agent("writer").work(ws, "Write draft.md.", until=[finished])
        with pytest.raises(MinicombError):  # Outside a loop there is no check to tell whether it did enough.
            await Agent("writer").chat(ws.fork()).say("Go on.")
        return work.attempts

    async def writer(turn):
        if turn.number == 1:
            turn.write("draft.md", "It rained. ")
            await asyncio.Event().wait()
        turn.write("draft.md", turn.read("draft.md") + "The end.")

    world.agent("writer", writer, turn_timeout_s=0.2)
    item = await world.run_one(pipeline)

    assert item.value == 2, item.reason
    assert item.files == {"draft.md": "It rained. The end."}
    first, second, _ = world.turns("writer")
    assert second.chat == first.chat
    assert "draft.md has no end" in second.message


async def test_an_error_that_outlasts_the_retries_fails_the_item(world):
    @step
    async def pipeline(ws):
        await Agent("writer").work(ws, "Write.")

    def writer(turn):
        raise TransientError("the endpoint is overloaded")

    world.limits["retries"] = 2
    world.agent("writer", writer)
    item = await world.run_one(pipeline)

    assert item.status == "failed"
    assert "the endpoint is overloaded" in item.reason
    assert len(world.turns("writer")) == 3


async def test_an_agents_sandbox_is_stopped_however_its_loop_ends(world):
    @check
    def good(ws):
        if ws.exists("break the check"):
            raise ValueError("a bug")
        if ws.exists("never pass"):
            yield "not good"

    @step
    async def pipeline(ws):
        await Agent("writer").work(ws, "Write.", until=[good])

    def writer(turn):
        if turn.exists("break the agent"):
            raise ValueError("a bug")

    world.agent("writer", writer)
    items = await world.run(
        pipeline,
        {
            "passes": {},
            "rejected": {"never pass": ""},
            "check": {"break the check": ""},
            "agent": {"break the agent": ""},
        },
    )

    statuses = {name: item.status for name, item in items.items()}
    assert statuses == {"passes": "done", "rejected": "rejected", "check": "failed", "agent": "failed"}
    assert len(world.sandboxes) == 4
    assert world.open_sandboxes == 0
