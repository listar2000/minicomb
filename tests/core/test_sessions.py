"""Sessions with agents and LLMs, single questions, and replies that must match a schema."""

import json

import pytest
from jsonschema import ValidationError, validate

from minicomb import LLM, Agent, MinicombError, step
from minicomb.protocols import Completion

NUMBER = {"type": "object", "properties": {"size": {"type": "integer"}}, "required": ["size"]}


async def test_an_agent_and_the_pipeline_see_each_others_edits_between_replies(world):
    @step
    async def pipeline(ws):
        await ws.write("notes.md", "0, ")
        # `summary.md` need not be there after a reply.
        async with Agent("helper").session(ws, writes=["notes.md", "summary.md"]) as session:
            replies = [await session.say("Go on with notes.md."), await ws.read("notes.md")]
            await ws.write("notes.md", "1, ")
            return [*replies, await session.say("Go on."), await ws.read("notes.md")]

    def helper(reply):
        reply.write("notes.md", f"{reply.read('notes.md')}{reply.number}")
        return f"Reply to {reply.message.splitlines()[0]}"

    world.agent("helper", helper)
    item = await world.run_one(pipeline)

    assert item.value == ["Reply to Go on with notes.md.", "0, 1", "Reply to Go on.", "1, 2"], item.reason
    assert item.files == {"notes.md": "1, 2"}
    assert [reply.session for reply in world.replies("helper")] == [1, 1]


async def test_the_end_of_a_step_closes_its_sessions(world):
    sessions = []

    @step
    async def talk(ws):
        sessions.append(Agent("helper").session(ws))
        await sessions[0].say("Hello.")

    @step
    async def pipeline(ws):
        await talk(ws)
        with pytest.raises(MinicombError, match="closed"):
            await sessions[0].say("Are you still there?")

    world.agent("helper", lambda reply: "Hello.")

    item = await world.run_one(pipeline)
    assert (item.status, len(world.replies("helper"))) == ("done", 1), item.reason


async def test_an_llm_session_remembers_and_a_question_does_not(world):
    @step
    async def pipeline(ws):
        session = LLM("editor").session()
        await session.say("I live in Bonn.")
        await session.say("Where do I live?")
        return await LLM("editor").ask("And where now?")

    world.llm("editor", [Completion("Good.", company="north"), "In Bonn.", "No idea."], options={"temperature": 0})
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
    one, still_one, other = [request.session for request in world.requests("editor")]
    assert one == still_one != other, "a service can keep a session where its cache is"
    assert [request.company for request in world.requests("editor")] == ["", "north", ""]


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
        return await Agent("helper").session(ws).say("How long is it?", schema=NUMBER)

    replies = ["Quite long.", '{"size": "nine metres"}', '{"size": 9}']
    world.agent("helper", lambda reply: replies[reply.number - 1])
    item = await world.run_one(pipeline)

    assert item.value == {"size": 9}, item.reason
    replies = world.replies("helper")
    assert [reply.session for reply in replies] == [1, 1, 1]
    assert "size" in replies[0].message, "a harness takes no schema, so the message has to say what is wanted"
    assert "size" in replies[2].message


@pytest.mark.parametrize("reply", ['{"value": ["heron", "owl"]}', '["heron", "owl"]'])
async def test_a_list_can_be_asked_of_a_service_that_gives_only_objects(world, reply):
    @step
    async def pipeline(ws):
        birds = {"type": "array", "items": {"$ref": "#/$defs/bird"}, "$defs": {"bird": {"enum": ["heron", "owl"]}}}
        return await LLM("editor").ask("Which birds?", schema=birds)

    world.llm("editor", [reply])
    item = await world.run_one(pipeline)

    assert item.value == ["heron", "owl"], item.reason
    [request] = world.requests("editor")
    assert request.schema["type"] == "object"
    validate({"value": ["heron", "owl"]}, request.schema)
    with pytest.raises(ValidationError):
        validate({"value": ["eagle"]}, request.schema)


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
