"""Each built-in harness doing one tiny edit, and a follow-up in the same chat, on Modal."""

import pytest

from minicomb.plugins.endpoint import OpenAIEndpoint
from minicomb.protocols import WORKSPACE, SandboxSpec, TurnEvent
from minicomb.settings import AgentSettings, load_plugin
from tests.live.needs import BEDROCK, MODAL_KEYS, SERVICES, Service, needs

pytestmark = [pytest.mark.live, pytest.mark.timeout(900), needs(*MODAL_KEYS)]


@pytest.mark.parametrize("service", SERVICES)
@pytest.mark.parametrize("name", ["basic", "claude-code", "pi"])
async def test_an_agent_edits_a_file_and_remembers_it_in_the_next_turn(name, service: Service, tmp_path):
    if name == "claude-code" and service is BEDROCK:
        pytest.skip("on Bedrock, Claude models have an address of their own")
    source, result = tmp_path / "source", tmp_path / "result"
    source.mkdir()
    (source / "note.txt").write_text("The door is red.\n")
    agent = AgentSettings("writer", harness=name, model=service.model)
    # Every harness gets the address that the guide shows. Claude Code adds `/v1` itself, so its harness has to cope.
    endpoint = OpenAIEndpoint(url=service.url, key=service.key)
    events: list[TurnEvent] = []

    sandbox = await load_plugin("sandbox", "modal", {}).create(SandboxSpec(image="python:3.12", lifetime_s=900))
    try:
        await sandbox.upload(source, WORKSPACE)
        chat = await load_plugin("harness", name, {}).open(sandbox, agent, endpoint)

        first = await chat.turn(
            "In note.txt, change the colour to blue. Remember the word heron, but do not write it anywhere yet.",
            on_event=events.append,
        )
        await sandbox.download(WORKSPACE, result)
        assert (result / "note.txt").read_text().strip() == "The door is blue."
        assert first.text
        assert {event.kind for event in events} >= {"text", "tool"}
        assert first.usage.input_tokens > 0
        assert first.usage.output_tokens > 0

        await chat.turn("Now write the word I asked you to remember to word.txt.", on_event=events.append)
        await sandbox.download(WORKSPACE, result)
        assert (result / "word.txt").read_text().strip().lower() == "heron"
        await chat.close()
    finally:
        await sandbox.stop()
