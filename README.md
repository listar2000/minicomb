<img src="docs/images/header.svg" alt="Minicomb" width="100%">

**Turn ideas into RL environments, benchmarks and datasets, automatically and at scale.**

Training and testing AI takes thousands of good tasks. Each one needs a real problem behind it, an environment that builds, a solution that works, and tests that wrong work cannot pass. People cannot write them fast enough. Agents can, but an agent that says it is done is often wrong.

Minicomb is a Python framework for pipelines in which AI agents do the work and your checks decide what is good enough. You write the whole production line once, step by step: find sources, pick ideas, build the environment, prove that it works, measure how hard it is, and improve it until it is right. Then you run it on hundreds of inputs, and only what passed comes out.

## What you can build

- **RL environments and benchmarks.** Agents write tasks for [Harbor](https://www.harborframework.com), which runs other agents at them and grades the work. Minicomb has Harbor prove that a task's own solution passes and an empty one does not, and let a model try the task several times. It shows your agent how that went, so that it can make the task harder or fairer. Some of [the examples](examples/README.md) follow processes that labs have published.
- **Sources and ideas.** Agents research a question, and checks compare each quote with the saved source. [This example](examples/cloud-task-sourcing/README.md) turns questions about how real systems fail into ideas for tasks.
- **Anything else that is files and can be checked,** such as datasets, documentation, websites, reports or ported code.

## What a pipeline looks like

This one tries to turn an idea into a task that a model solves only sometimes:

```python
from minicomb import Agent, Reject, Rubric, step, unchanged
from minicomb.harbor import noop_fails, oracle_passes, solve, valid

author = Agent("author")
solver = Agent("solver")

fair = Rubric(
    Agent("judge"),
    {
        "true": "The task poses the problem that idea.md describes.",
        "fair": "The tests check only what the instruction asks for.",
        "open": "The instruction does not give the solution away.",
    },
    reading=["idea.md", "task/"],
)
good = [valid.at("task"), (oracle_passes.at("task"), noop_fails.at("task")), fair]


@step(needs="idea.md", makes="task/")
async def environment(ws):
    ask = "Turn idea.md into a Harbor task, in task/. Leave its network on, because the solver is installed there."
    reading = {}
    for _ in range(3):
        await author.work(ws, ask, until=[unchanged(ws, "idea.md"), *good], reading=reading)
        trials = await solve(ws.at("task"), solver, times=4)
        if 0 < trials.pass_rate < 1:
            return {"pass_rate": trials.pass_rate}
        wish = "harder" if trials.passes else "fairer"
        ask = f"{trials.passes} of 4 solvers passed, see /reading/trials. Make the task {wish}, with its network on."
        reading = {"trials": trials.logs}
    raise Reject(f"{trials.passes} of 4 solvers still passed after three rounds")
```

`author.work` is a loop. The author works, then the checks run: the idea is as it was, the task's files are valid, its own solution passes, an empty one does not, and the judge is content. The two in the inner parentheses run at the same time. Whatever they find goes back to the author as its next message, for up to three attempts unless the settings say otherwise. `.at("task")` points a check at that folder. Then four solvers try the task, and the author gets to read what they did.

In one of our runs, the idea was a nightly import that loses rows of a CSV file. The judge sent the first version back, because its instruction named the causes. All four solvers passed the second one, so the author made it harder, and then two of four passed. That took 14 minutes and $0.88.

What minicomb brings to such a pipeline:

- **Plain Python.** A pipeline is an async function over a folder. Loops, branches and working in parallel are Python's own.
- **Your checks have the last word.** They are code, a judge who has to quote the files, or real trials. An input that does not pass in the end is given up, with the reason.
- **Large runs from a small machine.** Agents work in sandboxes at [Modal](docs/sandboxes/modal.md) or [Sail](docs/sandboxes/sail.md). In a run of 100 small items at Sail, all 100 agents worked at once, and minicomb itself used a third of one core and 151 MB meanwhile. [Docker](docs/sandboxes/docker.md) on your own machine works too.
- **Finished work is kept.** Each finished loop, check and set of trials is saved. After a crash or Ctrl-C, [the same command goes on from there](docs/record.md#resuming). If you change a step, you can repeat it for every input, and what came before it is used again.
- **Nothing is hidden.** You see live what each agent does, and what it costs as far as its program or the model's service tells. The [record](docs/record.md) of a run keeps what it thought, each command it ran, and the files it left.
- **Any model.** The names in the code point to a settings file. There you choose the model, its service, the [harness](docs/harnesses/README.md) and the sandbox, without touching the pipeline.

## A first run

Start with something small: an agent plans a trip, code checks that no stop is missing, and a judge reads the plan. With the model below, this took half a minute and less than a cent. You need Linux or macOS with Git and [uv](https://docs.astral.sh/uv/), a key for a service that runs models, and either Docker or an account at Modal.

**1. Install the `minicomb` command.** It is on GitHub only.

```sh
uv tool install "minicomb[modal] @ git+https://github.com/listar2000/minicomb@v0.1.1"
```

**2. Write the pipeline.** Save this as `trips.py` in an empty folder:

```python
from minicomb import LLM, Agent, Rubric, check, step, unchanged

writer = Agent("writer")


@check
def visits_every_stop(ws):
    plan = ws.read("plan.md")
    for stop in ws.json("trip.json")["stops"]:
        if stop not in plan:
            yield f"plan.md never mentions {stop}"


pleasant = Rubric(
    LLM("editor"),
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
        until=[unchanged(ws, "trip.json"), visits_every_stop, pleasant],
    )
```

**3. Say what the names mean.** Save this as `minicomb.toml` beside it:

```toml
[endpoint.default]
url = "https://ai-gateway.vercel.sh/v1"
key_env = "AI_GATEWAY_API_KEY"

[sandbox.default]
use = "modal"

[agent.writer]
provider = "vercel-ai-gateway"
model = "anthropic/claude-haiku-5.5"

[llm.editor]
model = "anthropic/claude-haiku-5.5"
```

This uses models from [Vercel AI Gateway](https://vercel.com/docs/ai-gateway) and sandboxes from [Modal](https://modal.com). To use Docker on your own machine, write `use = "docker"`. `provider` is what the agent's program, [Pi](docs/harnesses/pi.md), calls the service. [Another service for models](docs/endpoints/README.md) needs its address, its key, its own names for the models, and its own `provider` or none.

**4. Add your keys.** Save them as `.env` in the same folder. Docker needs none, so then the first line is enough:

```sh
AI_GATEWAY_API_KEY=...
MODAL_TOKEN_ID=...
MODAL_TOKEN_SECRET=...
```

**5. Add an item, and run.** Each folder in `items/` is one input, which we call an item:

```sh
mkdir -p items/lisbon
echo '{"days": 2, "stops": ["Castle", "Aquarium"]}' > items/lisbon/trip.json
minicomb run trips.py:day_plan items/ --dry
minicomb run trips.py:day_plan items/ --out runs/june
```

`--dry` loads the pipeline and the settings, lists the items, and sees whether the model's key is there. It starts nothing, so a wrong key or a missing Modal token shows only in the real run. The second command does the work. You may see a second attempt: this model likes to edit `trip.json` too, the first check tells it to put the file back, and it does. Then look at what came out:

```sh
cat runs/june/results/lisbon/plan.md
minicomb show runs/june lisbon
```

The last command lists the attempts, and says how to look into one: what the agent did, and what each check found. With `--json`, a script or an agent gets the same as data.

Run it again after you added more folders, and it does only what is new. To follow a long run from another terminal, use `minicomb watch runs/june`.

For a pipeline that makes tasks, such as the one at the top, [Harbor](docs/harbor.md) says what to install, and shows all the settings.

## Documentation

| Guide | What it covers |
| --- | --- |
| [Pipelines](docs/pipelines.md) | Writing steps, loops, checks and rubrics. |
| [Settings](docs/settings.md) | `minicomb.toml`. |
| [Command line](docs/cli.md) | `run`, `watch` and `show`, what their pages say, and JSON. |
| [Record](docs/record.md) | What a run saves, and how resuming works. |
| [Harbor](docs/harbor.md) | Running solvers at Harbor tasks. |
| [Harnesses](docs/harnesses/README.md) | Pi, Claude Code, or your own. |
| [Endpoints](docs/endpoints/README.md) | Vercel AI Gateway, Amazon Bedrock, another service, or your own. |
| [Sandboxes](docs/sandboxes/README.md) | Docker, Modal, Sail, or your own. |
| [Plug-ins](docs/plugins.md) | What all of these have in common, and how minicomb finds yours. |
| [Examples](examples/README.md) | Whole pipelines, with their prompts, checks, settings and inputs. |
| [Glossary](docs/glossary.md) | The one name we use for each concept. |

Minicomb is young. Until version 1.0, settings and interfaces may change from one version to the next, and the [release notes](https://github.com/listar2000/minicomb/releases) say how.

To work on minicomb, start with [AGENTS.md](AGENTS.md). It is for people as well as agents. Minicomb is open source, under the [Apache License 2.0](LICENSE).
