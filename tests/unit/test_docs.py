"""What the docs promise about themselves."""

import json
import re
import sys
from dataclasses import replace
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from threading import Thread
from typing import Any

import pytest

from minicomb import Agent, MinicombError, TransientError, step
from minicomb.cli.api_page import reference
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


PAGES = [page for page in ROOT.glob("*.md")] + [
    page
    for folder in ("docs", "contributing", "releases", "examples", ".agents")
    for page in (ROOT / folder).rglob("*.md")
]


def links(page: Path) -> list[str]:
    """What it links to or shows, without what is elsewhere on the web."""
    return re.findall(r"""(?:\]\(|src=")(?!https?:)([^)\s"]+)""", page.read_text())


def test_every_link_to_a_file_or_a_heading_leads_somewhere():
    def headings(page: Path) -> set[str]:
        titles = re.findall(r"^#+ (.+)$", page.read_text(), re.MULTILINE)
        return {re.sub(r"[^\w -]", "", title.lower()).replace(" ", "-") for title in titles}

    broken = []
    for page in PAGES:
        for link in links(page):
            file, _, heading = link.partition("#")
            target = (ROOT / file[1:] if file.startswith("/") else page.parent / file) if file else page
            moves = page.name.startswith("+") and not file.startswith("/")  # A release note ends up on another page.
            if moves or not target.exists() or (heading and heading not in headings(target)):
                broken.append(f"{page.relative_to(ROOT)}: {link}")
    assert not broken


def test_every_page_stands_in_its_place():
    """To add a folder, also say in contributing/architecture.md what belongs there."""
    top = {file.relative_to(DOCS).parts[0] for file in DOCS.rglob("*") if file.is_file()}
    assert top == {"README.md", "glossary.md", "write", "run", "setup", "api"}


@pytest.mark.parametrize(
    "page", [*DOCS.rglob("*.md"), *(ROOT / "contributing").rglob("*.md")], ids=lambda page: str(page.relative_to(ROOT))
)
def test_an_index_lists_every_page(page):
    index = page.parent / "README.md"
    if page.is_relative_to(ROOT / "contributing"):
        index = ROOT / "AGENTS.md"
    elif page == index or not index.exists():
        index = DOCS / "README.md"
    listed = [link.partition("#")[0] for link in links(index)]
    there = {ROOT / link[1:] if link.startswith("/") else (index.parent / link).resolve() for link in listed}
    assert page in there or page == DOCS / "README.md", f"{index.relative_to(ROOT)} has no link to it"


def test_every_page_that_the_code_names_is_there():
    """Such as in an error or in the help of a command."""
    named = {
        f"{file.relative_to(ROOT)}: {name}"
        for folder in ("src", "tests", "scripts", ".github")
        for file in (ROOT / folder).rglob("*")
        if file.suffix in {".py", ".sh", ".yml", ".md"}
        for name in re.findall(
            r"(?:(?<![\w/.-])|\{REPOSITORY\}/)((?:docs|contributing|releases)/[\w/.-]+\.md)\b", file.read_text()
        )
        if not (ROOT / name).exists()
    }
    assert named == set()


def test_every_public_name_says_what_it_is_for():
    found = [each for entries in reference().values() for entry in entries for each in (entry, *entry.parts)]
    assert [each.name for each in found if (each.module or each.short) and not each.text] == []


def test_the_next_release_can_use_every_note():
    notes = [file for file in (ROOT / "releases/next").iterdir() if file.name != "README.md"]
    named = re.compile(r"\+[a-z0-9-]+\.(breaks|new|fixed)\.md")
    assert [file.name for file in notes if not named.fullmatch(file.name) or not file.read_text().strip()] == []


def test_the_page_of_examples_lists_them_all():
    page = (ROOT / "examples/README.md").read_text()
    examples = [file.parent.name for file in (ROOT / "examples").glob("*/pipeline.py")]
    assert [name for name in examples if f"({name}/README.md)" not in page] == []


def test_the_guide_to_the_settings_shows_the_built_in_values(tmp_path):
    page = (DOCS / "run/settings.md").read_text()
    [tables] = re.findall(r"^```toml\n(\[run\].+?)^```", page, re.MULTILINE | re.DOTALL)
    (tmp_path / "minicomb.toml").write_text(tables)
    settings = load_settings(tmp_path / "minicomb.toml")
    assert replace(settings.run, item_timeout_s=None) == RunSettings()
    assert settings.sandbox("default") == SandboxSettings()
    assert replace(settings.agent("default"), provider="", model="") == AgentSettings()


@pytest.fixture
def shown(tmp_path, monkeypatch) -> dict[str, Any]:
    """The pipelines in the README and in the guide to Harbor by name, and `settings`, those shown beside each."""
    monkeypatch.setattr(sys, "path", [*sys.path])
    found: dict[str, Any] = {"settings": {}}
    for page in (ROOT / "README.md", DOCS / "write/harbor.md"):
        code, settings = (
            re.findall(rf"^```{kind}\n(.+?)^```", page.read_text(), re.MULTILINE | re.DOTALL)[0]
            for kind in ("python", "toml")
        )
        [name] = re.findall(r"^@step.*\nasync def (\w+)", code, re.MULTILINE)
        file = tmp_path / f"{tmp_path.name}_{name}.py"  # Python keeps modules by name, so each test needs its own.
        file.write_text(code)
        found[name] = load_pipeline(f"{file}:{name}")
        (tmp_path / "minicomb.toml").write_text(settings)
        found["settings"][name] = load_settings(tmp_path / "minicomb.toml")
    return found


async def test_the_first_run_in_the_readme_works(world, shown):
    def writer(reply):
        first = len(world.replies("writer")) == 1
        reply.write("plan.md", "The Castle." if first else "The Castle, then the Aquarium.")

    world.agent("writer", writer)
    world.llm("editor", [{name: score(1, ("plan.md", "The Castle")) for name in ("clear", "realistic")}])

    item = await world.run_one(shown["day_plan"], {"trip.json": {"days": 2, "stops": ["Castle", "Aquarium"]}})

    assert item.status == "done", item.reason
    assert "never mentions Aquarium" in world.replies("writer")[1].message
    settings = shown["settings"]["day_plan"]
    assert (set(settings.agents), set(settings.llms)) == ({"writer"}, {"editor"})


async def test_the_task_pipeline_in_the_guide_makes_a_task_harder_that_every_solver_passes(world, shown):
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

    item = await world.run_one(shown["environment"], {"idea.md": "A lost lease."})

    assert (item.status, item.value) == ("done", {"pass_rate": 0.25}), item.reason
    first, repair, harder = (reply.message for reply in world.replies("author"))
    assert "A lost lease." in first
    assert "It names the cause." in repair
    assert "All four solvers passed" in harder and "/reading/trials" in harder
    assert "task/instruction.md" in item.files
    agents = shown["settings"]["environment"].agents
    assert (set(agents), agents["solver"].service) == ({"default", "solver"}, "harbor")
    assert not [name for name, agent in agents.items() if "your/" in agent.model]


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
    save_example("setup/harnesses/custom.md")
    path = {"PATH": "/workspace/bin:/usr/local/bin:/usr/bin:/bin"}
    world.agent("writer", harness="my_plugins:MiniSweAgent", options={"effort": "low"}, env=path)

    @step
    async def pipeline(ws):
        await ws.run("chmod +x bin/mini", writes="bin/")
        session = Agent("writer").session(ws)
        return [await session.say("Swim."), await session.say("Then rest.")]

    item = await world.run_one(pipeline, {"bin/mini": MINI})

    assert item.value == ["I wrote it."] * 2, item.reason
    assert item.files["plan.md"] == "Swim.\nThen rest."
    assert (world.state.tokens, world.state.cost_usd) == (68, 1.0)


async def test_the_provider_in_the_guide_works(save_example):
    save_example("setup/providers/custom.md")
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
