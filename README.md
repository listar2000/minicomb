# Minicomb

Minicomb runs pipelines in which AI agents edit a folder until your checks pass. You write ordinary async Python. Minicomb handles the sandboxes, copying, retrying and saving.

> Minicomb is being built. The interfaces and the core tests exist, and most of the code behind them does not. `uv run python scripts/progress.py` shows how far it is.

This is a whole pipeline, with one agent, one check in code, one rubric and one step:

```python
from minicomb import LLM, Agent, Rubric, check, step

writer = Agent("writer")
editor = LLM("editor")


@check
def cites_sources(ws):
    brief = ws.read("brief.md")
    for source in ws.json("input.json")["sources"]:
        if source not in brief:
            yield f"brief.md never cites {source}"


useful = Rubric(
    editor,
    {
        "clear": "A customer knows what changed.",
        "actionable": "A customer knows what to do next.",
    },
)


@step(needs="input.json", makes="brief.md")
async def release_brief(ws):
    await writer.work(
        ws,
        "Turn input.json into a one-page brief.md.",
        until=[cites_sources, useful],
    )
```

The names in the code point to `minicomb.toml`, so changing the model or the sandbox needs no code change:

```toml
[endpoint.default]
url = "https://openrouter.ai/api/v1"
key_env = "OPENROUTER_API_KEY"

[sandbox.default]
use = "modal"
image = "python:3.12"

[agent.writer]
harness = "basic"
model = "your/model"

[llm.editor]
model = "your/model"
```

Run it on every folder in `items/`, watch it, and see what happened:

```sh
minicomb run brief.py:release_brief items/ --out runs/june
minicomb watch runs/june
minicomb show runs/june
```

Running the first command again resumes the run and repeats only what had not finished.

## Documentation

| Guide | What it covers |
| --- | --- |
| [Glossary](docs/glossary.md) | The one name we use for each concept. |
| [Pipelines](docs/pipelines.md) | Writing steps, loops, checks and rubrics. |
| [Settings](docs/settings.md) | `minicomb.toml`. |
| [Command line](docs/cli.md) | `run`, `watch` and `show`. |
| [Record](docs/record.md) | What a run saves, and how resuming works. |
| [Plug-ins](docs/plugins.md) | Adding a sandbox provider, harness, endpoint or trial runner. |

To work on minicomb, start with [AGENTS.md](AGENTS.md). It is for people as well as agents.
