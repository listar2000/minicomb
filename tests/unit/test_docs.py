"""What the docs promise about themselves."""

import json
import os
import re
import sys
from dataclasses import replace
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from threading import Thread
from typing import Any

import pytest

from minicomb import Agent, MinicombError, TransientError, step
from minicomb.engine.runner import load_pipeline
from minicomb.protocols import Completion, CompletionRequest, Message, Usage
from minicomb.settings import AgentSettings, RunSettings, SandboxSettings, load_plugin, load_settings
from tests.support.world import score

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


def test_the_other_words_of_the_glossary_are_in_alphabetical_order():
    _, others = (DOCS / "glossary.md").read_text().split("\n# The other words\n")
    terms = re.findall(r"^##+ (.+)$", others, re.MULTILINE)
    assert terms == sorted(terms, key=str.casefold)


def test_nobody_says_chat_or_turn():
    """The glossary has session, attempt, message and reply for these. Verbs are fine, and so are names of others."""
    old = (
        r"\b[Cc]hats?\b(?![ /.]completion)|_(chat|turn)s?\b|\bturns?_(?!end)|\b(an?|the|each|its|last|next|one) turn\b"
    )
    pages = [ROOT / "README.md", ROOT / "AGENTS.md", *DOCS.rglob("*.md"), *(ROOT / "src").rglob("*.py")]
    said = [
        f"{page.relative_to(ROOT)}:{number}: {line.strip()}"
        for page in pages
        if page.name != "glossary.md" and page.parent.name != "releases"
        for number, line in enumerate(page.read_text().splitlines(), 1)
        if re.search(old, line)
    ]
    assert not said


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


def test_the_page_of_examples_lists_them_all():
    page = (ROOT / "examples/README.md").read_text()
    examples = [file.parent.name for file in (ROOT / "examples").glob("*/pipeline.py")]
    assert [name for name in examples if f"({name}/README.md)" not in page] == []


def test_the_guide_to_the_settings_shows_the_built_in_values(tmp_path):
    [tables] = re.findall(r"^```toml\n(\[run\].+?)^```", (DOCS / "settings.md").read_text(), re.MULTILINE | re.DOTALL)
    (tmp_path / "minicomb.toml").write_text(tables)
    settings = load_settings(tmp_path / "minicomb.toml")
    assert replace(settings.run, item_timeout_s=None) == RunSettings()
    assert settings.sandbox("default") == SandboxSettings()
    assert replace(settings.agent("default"), provider="", model="") == AgentSettings()


@pytest.fixture
def readme(tmp_path, monkeypatch) -> dict[str, Any]:
    """The pipelines in the README by name, and its settings."""
    blocks = re.findall(r"^```(python|toml)\n(.+?)^```", (ROOT / "README.md").read_text(), re.MULTILINE | re.DOTALL)
    monkeypatch.setattr(sys, "path", [*sys.path])
    found: dict[str, Any] = {}
    for n, (language, text) in enumerate(blocks):
        file = tmp_path / f"{tmp_path.name}_{n}.py"  # Python keeps modules by name, so each test needs its own.
        file.write_text(text)
        if language == "toml":
            found["settings"] = load_settings(file)
        else:
            [name] = re.findall(r"^@step.*\nasync def (\w+)", text, re.MULTILINE)
            found[name] = load_pipeline(f"{file}:{name}")
    return found


async def test_the_first_run_in_the_readme_works(world, readme):
    def writer(reply):
        first = len(world.replies("writer")) == 1
        reply.write("plan.md", "The Castle." if first else "The Castle, then the Aquarium.")

    world.agent("writer", writer)
    world.llm("editor", [{name: score(1, ("plan.md", "The Castle")) for name in ("clear", "realistic")}])

    item = await world.run_one(readme["day_plan"], {"trip.json": {"days": 2, "stops": ["Castle", "Aquarium"]}})

    assert item.status == "done", item.reason
    assert "never mentions Aquarium" in world.replies("writer")[1].message
    assert (set(readme["settings"].agents), set(readme["settings"].llms)) == ({"writer"}, {"editor"})


async def test_the_task_pipeline_in_the_readme_makes_a_task_harder_that_every_solver_passes(world, readme):
    def author(reply):
        for name in ("task.toml", "instruction.md", "environment/Dockerfile", "solution/solve.sh", "tests/test.sh"):
            reply.write(name, "" if name == "task.toml" else "Something.")

    rewards = iter([1.0] * 5 + [0.0] * 3)  # Of the first four solvers, then of the next four.

    def trial(run):
        if run.solver is None:
            return 0.0 if (run.task / "solution/solve.sh").read_text() == "#!/bin/sh\n" else 1.0
        return next(rewards)

    world.agent("author", author)
    world.agent("solver")
    judged = iter([0, 1, 1])  # The first version gives the solution away.
    quote = ("instruction.md", "Something")
    world.agent(
        "judge", lambda reply: {"open": score(next(judged), quote, why="It names the cause."), "fair": score(1, quote)}
    )
    world.trials(trial)

    item = await world.run_one(readme["environment"], {"idea.md": "A lost lease."})

    assert (item.status, item.value) == ("done", {"pass_rate": 0.25}), item.reason
    first, repair, harder = (reply.message for reply in world.replies("author"))
    assert "A lost lease." in first
    assert "It names the cause." in repair
    assert "All four solvers passed" in harder and "/reading/trials" in harder
    assert "task/instruction.md" in item.files


MINI = """#!/usr/bin/env python3
# Does what mini-swe-agent would, without a model: it writes a file, and saves the session where it is told to.
import json, pathlib, sys
given = dict(zip(sys.argv, sys.argv[1:]))
pathlib.Path("plan.md").write_text(given["--task"])
said = {"role": "assistant", "content": "I wrote it.", "extra": {"response": {
    "usage": {"prompt_tokens": 30, "completion_tokens": 4, "cost": 0.5}}}}
end = {"role": "exit", "content": "", "extra": {"exit_status": "Submitted", "submission": ""}}
pathlib.Path(given["--output"]).write_text(json.dumps({"messages": [said, end]}, indent=2))
print("Saved.")
"""


async def test_the_harness_in_the_guide_works(world, save_example, tmp_path, monkeypatch):
    save_example("harnesses/custom.md")
    (tmp_path / "mini").write_text(MINI)
    (tmp_path / "mini").chmod(0o755)
    monkeypatch.setenv("PATH", f"{tmp_path}:{os.environ['PATH']}")
    world.agent("writer", harness="my_plugins:MiniSweAgent", options={"effort": "low"})

    @step
    async def pipeline(ws):
        session = Agent("writer").session(ws)
        return [await session.say("Swim."), await session.say("Then rest.")]

    item = await world.run_one(pipeline)

    assert item.value == ["I wrote it."] * 2, item.reason
    assert item.files == {"plan.md": "Swim.\nThen rest."}
    assert (world.state.tokens, world.state.cost_usd) == (68, 1.0)


async def test_the_provider_in_the_guide_works(save_example):
    save_example("providers/custom.md")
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
        endpoint = load_plugin("provider", "my_plugins:PlainEndpoint", {"url": url, "key": "a-key"})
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
