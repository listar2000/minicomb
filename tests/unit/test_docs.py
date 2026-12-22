"""What the docs promise about themselves."""

import re
from pathlib import Path

from minicomb import Agent, TransientError, step
from minicomb.protocols import Completion, ToolCall

DOCS = Path(__file__).parents[2] / "docs"


def test_the_glossary_is_in_alphabetical_order():
    terms = re.findall(r"^##+ (.+)$", (DOCS / "glossary.md").read_text(), re.MULTILINE)
    assert terms == sorted(terms, key=str.casefold)


async def test_the_harness_in_the_plug_in_guide_works(world, tmp_path, monkeypatch):
    [example] = re.findall(r"^```python\n(.+?)^```", (DOCS / "plugins.md").read_text(), re.MULTILINE | re.DOTALL)
    (tmp_path / "my_plugins.py").write_text(example)
    monkeypatch.syspath_prepend(tmp_path)
    world.agent("writer", harness="my_plugins:ScriptHarness", options={"effort": "low"})
    world.command_errors = [TransientError("The sandbox did not answer")]
    call = ToolCall("1", "bash", {"script": "echo Swim. > plan.md; echo saved"})
    world.llm("writer", [Completion("", (call,)), Completion("", (call,)), "I wrote it."])

    @step
    async def pipeline(ws):
        return (await Agent("writer").work(ws, "Write plan.md.")).text

    item = await world.run_one(pipeline)

    assert item.files["plan.md"] == "Swim.\n", item.reason
    assert item.value == "I wrote it."
    last = world.requests("writer")[-1]
    assert [message.role for message in last.messages] == ["system", "user", "assistant", "tool"]
    assert "saved" in last.messages[-1].text
    assert last.options == {"effort": "low"}
