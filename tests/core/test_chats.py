"""Chats with agents and LLMs, single questions, and replies that must match a schema."""

import json

import pytest

from minicomb import LLM, Agent, MinicombError, step
from minicomb.protocols import Completion
from tests.support.world import on_fakes

NUMBER = {"type": "object", "properties": {"size": {"type": "integer"}}, "required": ["size"]}


async def test_an_agent_and_the_pipeline_see_each_others_edits_between_turns(world):
    @step
    async def pipeline(ws):
        await ws.write("notes.md", "0, ")
        # `summary.md` need not be there after a reply.
        async with Agent("helper").chat(ws, writes=["notes.md", "summary.md"]) as chat:
            replies = [await chat.say("Go on with notes.md."), await ws.read("notes.md")]
            await ws.write("notes.md", "1, ")
            return [*replies, await chat.say("Go on."), await ws.read("notes.md")]

    def helper(turn):
        turn.write("notes.md", f"{turn.read('notes.md')}{turn.number}")
        return f"Reply to {turn.message.splitlines()[0]}"

    world.agent("helper", helper)
    item = await world.run_one(pipeline)

    assert item.value == ["Reply to Go on with notes.md.", "0, 1", "Reply to Go on.", "1, 2"], item.reason
    assert item.files == {"notes.md": "1, 2"}
    assert [turn.chat for turn in world.turns("helper")] == [1, 1]


@on_fakes  # Only there does a chat have a sandbox of its own.
async def test_the_end_of_a_step_closes_its_chats(world):
    @step
    async def talk(ws):
        await Agent("helper").chat(ws).say("Hello.")
        return world.open_sandboxes

    @step
    async def pipeline(ws):
        return [await talk(ws), world.open_sandboxes]

    world.agent("helper", lambda turn: "Hello.")

    assert (await world.run_one(pipeline)).value == [1, 0]


async def test_an_llm_chat_remembers_and_a_question_does_not(world):
    @step
    async def pipeline(ws):
        chat = LLM("editor").chat()
        await chat.say("I live in Bonn.")
        await chat.say("Where do I live?")
        return await LLM("editor").ask("And where now?")

    world.llm("editor", ["Good.", "In Bonn.", "No idea."], options={"temperature": 0})
    item = await world.run_one(pipeline)

    assert item.value == "No idea.", item.reason
    first, second, question = [
        [(message.role, message.text) for message in request.messages if message.role != "system"]
        for request in world.requests("editor")
    ]
    assert first == [("user", "I live in Bonn.")]
    assert second == [*first, ("assistant", "Good."), ("user", "Where do I live?")]
    assert question == [("user", "And where now?")]
    assert all(request.options == {"temperature": 0} for request in world.requests("editor"))


async def test_a_reply_that_was_cut_off_is_never_taken_for_a_whole_one(world):
    @step
    async def pipeline(ws):
        with pytest.raises(MinicombError):
            await LLM("editor").ask("Describe it.")
        return await LLM("editor").ask("How long is it?", schema=NUMBER)

    world.llm("editor", [Completion("It is", cut=True), Completion('{"size": ', cut=True), {"size": 9}])
    item = await world.run_one(pipeline)

    assert item.value == {"size": 9}, item.reason


async def test_a_reply_that_breaks_its_schema_goes_back_with_what_is_wrong(world):
    @step
    async def pipeline(ws):
        return await Agent("helper").chat(ws).say("How long is it?", schema=NUMBER)

    replies = ["Quite long.", '{"size": "nine metres"}', '{"size": 9}']
    world.agent("helper", lambda turn: replies[turn.number - 1])
    item = await world.run_one(pipeline)

    assert item.value == {"size": 9}, item.reason
    turns = world.turns("helper")
    assert [turn.chat for turn in turns] == [1, 1, 1]
    assert "size" in turns[0].message, "a harness takes no schema, so the message has to say what is wanted"
    assert "size" in turns[2].message


async def test_a_model_that_never_matches_the_schema_is_an_error(world):
    @step
    async def pipeline(ws):
        with pytest.raises(MinicombError):
            await LLM("editor").ask("How long is it?", schema=NUMBER)
        return "caught"

    world.llm("editor", lambda request: json.dumps({"length": 9}))
    item = await world.run_one(pipeline)

    assert item.value == "caught", item.reason
    requests = world.requests("editor")
    assert len(requests) == 4, "the question, and three corrections"
    assert all(request.schema == NUMBER for request in requests)
