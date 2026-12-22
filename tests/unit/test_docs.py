"""What the docs promise about themselves."""

import json
import re
import sys
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from threading import Thread

import pytest

from minicomb import Agent, MinicombError, TransientError, step
from minicomb.protocols import Completion, CompletionRequest, Message, ToolCall, Usage
from minicomb.settings import load_plugin

ROOT = Path(__file__).parents[2]
DOCS = ROOT / "docs"


@pytest.fixture
def save_example(tmp_path, monkeypatch):
    """Save the Python file that a guide shows, where minicomb finds it."""

    def save(guide: str) -> None:
        [example] = re.findall(
            r"^```python\n# my_plugins.py\n(.+?)^```", (DOCS / guide).read_text(), re.MULTILINE | re.DOTALL
        )
        (tmp_path / "my_plugins.py").write_text(example)
        monkeypatch.syspath_prepend(tmp_path)
        monkeypatch.delitem(sys.modules, "my_plugins", raising=False)

    return save


def test_the_glossary_is_in_alphabetical_order():
    terms = re.findall(r"^##+ (.+)$", (DOCS / "glossary.md").read_text(), re.MULTILINE)
    assert terms == sorted(terms, key=str.casefold)


def test_every_link_to_a_file_or_a_heading_leads_somewhere():
    def headings(page: Path) -> set[str]:
        titles = re.findall(r"^#+ (.+)$", page.read_text(), re.MULTILINE)
        return {re.sub(r"[^\w -]", "", title.lower()).replace(" ", "-") for title in titles}

    broken = []
    for page in [*ROOT.glob("*.md"), *DOCS.rglob("*.md"), *(ROOT / "examples").rglob("*.md")]:
        for link in re.findall(r"\]\((?!https?:)([^)\s]+)\)", page.read_text()):
            file, _, heading = link.partition("#")
            target = page.parent / file if file else page
            if not target.exists() or (heading and heading not in headings(target)):
                broken.append(f"{page.relative_to(ROOT)}: {link}")
    assert not broken


async def test_the_harness_in_the_guide_works(world, save_example):
    save_example("harnesses/custom.md")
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


async def test_the_endpoint_in_the_guide_works(save_example):
    save_example("endpoints/custom.md")
    asked, statuses = [], [503, 400, 200]

    class Service(BaseHTTPRequestHandler):
        def do_POST(self):
            question = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            asked.append((self.headers["Authorization"], question))
            answer = json.dumps({"text": "Lisbon.", "input_tokens": 12, "output_tokens": 3}).encode()
            self.send_response(statuses[len(asked) - 1])
            self.send_header("Content-Length", str(len(answer)))
            self.end_headers()
            self.wfile.write(answer)

        def log_message(self, format, *args): ...

    with HTTPServer(("127.0.0.1", 0), Service) as server:
        Thread(target=server.serve_forever, daemon=True).start()
        url = f"http://127.0.0.1:{server.server_port}/answer"
        endpoint = load_plugin("endpoint", "my_plugins:PlainEndpoint", {"url": url, "key": "a-key"})
        request = CompletionRequest("m", (Message("user", "Where to?"),), options={"effort": "low"})
        with pytest.raises(TransientError, match="503"):
            await endpoint.complete(request)
        with pytest.raises(MinicombError, match="400") as refused:
            await endpoint.complete(request)
        assert not isinstance(refused.value, TransientError)
        assert await endpoint.complete(request) == Completion("Lisbon.", usage=Usage(12, 3))
        server.shutdown()

    question = {"model": "m", "messages": [{"role": "user", "text": "Where to?"}], "schema": None, "effort": "low"}
    assert asked == [("Bearer a-key", question)] * 3
