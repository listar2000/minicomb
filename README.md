<img src="docs/images/header.svg" alt="Minicomb" width="100%">

Minicomb runs pipelines in which AI agents edit a folder until your checks pass. You write ordinary async Python. Minicomb handles the sandboxes, copying, retrying and saving.

This is a whole pipeline, with one agent, one check in code, one rubric and one step:

```python
from minicomb import LLM, Agent, Rubric, check, step

writer = Agent("writer")
editor = LLM("editor")


@check
def visits_every_stop(ws):
    plan = ws.read("plan.md")
    for stop in ws.json("trip.json")["stops"]:
        if stop not in plan:
            yield f"plan.md never mentions {stop}"


pleasant = Rubric(
    editor,
    {
        "clear": "A visitor can follow it.",
        "realistic": "Each day fits in a day.",
    },
)


@step(needs="trip.json", makes="plan.md")
async def day_plan(ws):
    await writer.work(
        ws,
        "Plan the trip in trip.json day by day, in plan.md.",
        until=[visits_every_stop, pleasant],
    )
```

The names in the code point to `minicomb.toml`, so changing the model or the sandbox needs no code change:

```toml
[endpoint.default]
url = "https://ai-gateway.vercel.sh/v1"
key_env = "AI_GATEWAY_API_KEY"

[sandbox.default]
use = "modal"
image = "python:3.12"

[agent.writer]
model = "your/model"

[llm.editor]
model = "your/model"
```

Run it on every folder in `items/`, watch it, and see what happened:

```sh
minicomb run trips.py:day_plan items/ --out runs/june
minicomb watch runs/june
minicomb show runs/june
```

What each finished item made is in `runs/june/results/`. Running the first command again resumes the run and repeats only what had not finished.

## A first run

Minicomb is on GitHub only. Install the `minicomb` command from there with [uv](https://docs.astral.sh/uv/):

```sh
uv tool install "minicomb[modal] @ git+https://github.com/listar2000/minicomb"
```

Save the two examples above as `trips.py` and `minicomb.toml` in an empty folder. A run also needs:

- **A model.** Put its ID in place of `your/model`, and the key of its service in a file named `.env` in the same folder, as `AI_GATEWAY_API_KEY=...`. The example uses Vercel AI Gateway. [Amazon Bedrock](docs/endpoints/amazon-bedrock.md) is supported too, and [any OpenAI-compatible API](docs/endpoints/README.md) works.
- **Pi.** Agents work with [Pi](https://github.com/earendil-works/pi), an open-source agent program that runs on your machine. [Install it](docs/harnesses/pi.md#install) first, or choose [another harness](docs/harnesses/README.md), such as Claude Code.
- **A place for sandboxes.** For Modal, add the `MODAL_TOKEN_ID=...` and `MODAL_TOKEN_SECRET=...` of your account to `.env`. To use Docker on your machine, write `use = "docker"`. Then you need no account, and can leave out `[modal]` when you install.
- **An item.** For this pipeline, that is a folder with a `trip.json`:

```sh
mkdir -p items/lisbon
echo '{"days": 2, "stops": ["Castle", "Aquarium"]}' > items/lisbon/trip.json
minicomb run trips.py:day_plan items/ --dry
```

`--dry` checks the pipeline, the settings, the items, the model's key and whether Pi is installed, and starts nothing. Without it, and with `--out runs/june`, the run starts. It costs what the model and Modal charge.

## Documentation

| Guide | What it covers |
| --- | --- |
| [Glossary](docs/glossary.md) | The one name we use for each concept. |
| [Pipelines](docs/pipelines.md) | Writing steps, loops, checks and rubrics. |
| [Settings](docs/settings.md) | `minicomb.toml`. |
| [Command line](docs/cli.md) | `run`, `watch` and `show`. |
| [Record](docs/record.md) | What a run saves, and how resuming works. |
| [Harnesses](docs/harnesses/README.md) | Pi, Claude Code, or your own. |
| [Endpoints](docs/endpoints/README.md) | Vercel AI Gateway, Amazon Bedrock, another service, or your own. |
| [Sandboxes](docs/sandboxes/README.md) | Docker, Modal, or your own. |
| [Harbor](docs/harbor.md) | Running solvers at Harbor tasks. |
| [Plug-ins](docs/plugins.md) | What all of these have in common, and how minicomb finds yours. |
| [Example](examples/cloud-task-sourcing/README.md) | A whole pipeline, with its prompt, checks, rubric and settings. |

To work on minicomb, start with [AGENTS.md](AGENTS.md). It is for people as well as agents.

Minicomb is open source, under the [Apache License 2.0](LICENSE).
