<img src="docs/images/header.svg" alt="Minicomb" width="100%">

**Turn ideas into RL environments, benchmarks and datasets, automatically and at scale.**

Training and testing AI takes thousands of good tasks. Each one needs a real problem behind it, an environment that builds, a solution that works, and tests that wrong work cannot pass. People cannot write them fast enough. Agents can, but an agent that says it is done is often wrong.

Minicomb is a Python framework for pipelines in which AI agents do the work and your checks decide what is good enough. You write the whole production line once, step by step: find sources, pick ideas, build the environment, prove that it works, measure how hard it is, and improve it until it is right. Then you run it on hundreds of inputs, and only what passed comes out.

> Minicomb is young and changes fast. Any release can break pipelines, settings and records that worked before. The [release notes](https://github.com/listar2000/minicomb/releases) say what changed.

## What a pipeline looks like

This one turns an idea into a task. If every solver passes it, the author gets to make it harder:

```python
from minicomb import Agent, Rubric, step
from minicomb.harbor import noop_fails, oracle_passes, solve, valid

author, judge, solver = Agent("author"), Agent("judge"), Agent("solver")

WRITE = """
Write a Harbor task for the idea below, and make up the program and the data that it needs.
Your working folder is the task: task.toml goes straight into it, not into a folder of its own.
Leave the task's network on.
"""
HARDEN = "All four solvers passed. See how, and add a fair difficulty that they would miss."

fair = Rubric(
    judge,
    {
        "open": "The instruction does not give the solution away.",
        "fair": "The tests check only what the instruction asks for.",
    },
)
checks = [valid, oracle_passes, noop_fails, fair]


@step(input="idea.md", writes="task/")
async def environment(ws):
    task = ws.at("task")
    await author.work(task, WRITE + await ws.read("idea.md"), until=checks)

    trials = await solve(task, solver, times=4)
    if trials.passes == 4:
        await author.work(task, HARDEN, until=checks, reading={"trials": trials.logs})
        trials = await solve(task, solver, times=4)

    return {"pass_rate": trials.pass_rate}
```

`author.work` is a loop. The author works, then the checks run: the task's files are valid, its own solution passes, an empty one does not, and the judge is content. What they find goes back to the author as its next message, for up to three attempts. If there are still problems then, the idea is given up, with the reason. `solve` has a model try the finished task.

In one of our runs, the idea was an invoice program whose totals are a few cents off, and Claude Haiku 5.5 had all three roles. This is how it went, as `minicomb show` prints it:

![The page of the item clever-amber-owl, which is done after 6:21, for $0.057, with a pass rate of 1.0. The author passed at once, and so did 4 of 4 trials of the solver. To make the task harder, the author took three attempts: one was not fair, one was not open, and the third passed. Again, 4 of 4 trials passed.](docs/images/show.svg)

All four solvers passed the first version, so the author added a trap with very large amounts. The judge sent it back twice: first the tests checked something that the instruction did not ask for, and then the instruction gave the trap away. The author reported that the solvers' approach would now fail, but all four passed again. So the task is sound and still too easy, and you know that because the pipeline measured it.

What comes out is a folder that Harbor can run, with the instruction, the environment, the solution and the tests. To go on until some solvers fail, put the last part in a loop.

## What you can build

- **RL environments and benchmarks,** as above. [Harbor](https://www.harborframework.com) runs agents at tasks and grades their work. Minicomb makes the tasks.
- **Sources and ideas.** Agents research a question, and code compares each quote with a saved copy of the source.
- **Anything else that is files and can be checked,** such as datasets, documentation, websites, reports or ported code.

The [catalog of examples](examples/README.md) has whole pipelines that you can copy and change. Most of them follow a process that a lab has published.

## Why not a script around a coding agent?

You could write one. For hundreds of inputs, you would then also have to build what minicomb already has:

- **Your checks have the last word.** They are code, a judge that has to quote the files, or real trials. An input that does not pass in the end is given up, with the reason.
- **Finished work is kept.** After a crash or Ctrl-C, [`minicomb resume` goes on from there](docs/record.md#resuming).
- **It runs at scale.** Agents work in sandboxes, in [Docker](docs/sandboxes/docker.md) on your machine or at [Modal](docs/sandboxes/modal.md) or [Sail](docs/sandboxes/sail.md). In a test at Sail, 100 agents worked at once.
- **Nothing is hidden.** The [record](docs/record.md) of a run has the versions of the files and what the checks found. For `agent.work`, it can also have the thoughts and commands of the latest session, as the [harness](docs/harnesses/README.md) reports them.
- **Any model.** You choose the model, its provider and the harness in a settings file, without touching the pipeline. A role can also run on your own [subscription plan](docs/providers/plans.md), such as ChatGPT.
- **It is still plain Python.** A pipeline is an async function over a folder. Loops, branches and working in parallel are Python's own.

## A first run

Start with something small: an agent plans a trip, code checks that no stop is missing, and a judge reads the plan. This cost us less than a cent. You need Linux or macOS with Git, [uv](https://docs.astral.sh/uv/) and [Docker](docs/sandboxes/docker.md), which needs Linux 6.8 or newer and gives the container of an item some extra rights, and a key for [Vercel AI Gateway](https://vercel.com/docs/ai-gateway) or [another service that runs models](docs/providers/README.md).

**1. Install the `minicomb` command.** It is on GitHub only.

```sh
uv tool install "minicomb @ git+https://github.com/listar2000/minicomb@v0.4.0"
```

**2. Write the pipeline.** Save this as `trips.py` in an empty folder:

```python
from minicomb import LLM, Agent, Rubric, check, step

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


@step(input="trip.json", writes="plan.md")
async def day_plan(ws):
    await writer.work(
        ws,
        "Plan the trip in trip.json day by day, in plan.md.",
        writes="plan.md",
        until=[visits_every_stop, pleasant],
    )
```

**3. Say which model each name stands for.** Save this as `minicomb.toml` beside it:

```toml
[agent.writer]
model = "vercel:anthropic/claude-haiku-5.5"

[llm.editor]
model = "vercel:anthropic/claude-haiku-5.5"
```

`vercel` is the service that has the model. Store your key for it once on this machine:

```sh
minicomb providers add vercel
```

Each name can use another model and another [provider](docs/providers/README.md), such as Amazon Bedrock or a proxy. The agent works in Docker on your machine. To run many at once, use [Modal](docs/sandboxes/modal.md) or [Sail](docs/sandboxes/sail.md).

**4. Write an input, and run.** The pipeline takes a file and finds it as `trip.json`. Each file that you give is an item:

```sh
mkdir trips
echo '{"days": 2, "stops": ["Castle", "Aquarium"]}' > trips/lisbon.json
minicomb run trips.py:day_plan trips/lisbon.json
```

**5. Look at what came out.**

```sh
cat records/runs/*/*/output/plan.md  # of every run so far
minicomb show
```

`show` has a row for the item, under a [name](docs/cli.md#names) such as `happy-winter-horse`. `minicomb show happy-winter-horse` shows its attempts, and the folder of its own `output/`. If there was a second one, a check did its job. This model likes to edit `trip.json` too, but it may write only `plan.md`, so minicomb puts the other file back. For several trips at once, type `trips/*.json`. An input can also be [a prompt or a folder](docs/cli.md#the-input-file).

To run the pipeline at the top, follow [Your first task](docs/harbor.md#your-first-task). It has an item, the settings and the command.

## Documentation

**Write a pipeline.** After your first run, read [Under the hood](docs/under-the-hood.md). It takes less than ten minutes.

| Guide | What it covers |
| --- | --- |
| [Under the hood](docs/under-the-hood.md) | What happens while a pipeline runs: where the files are, what an agent remembers, what survives a crash. And what that means for how you write one. |
| [Pipelines](docs/pipelines.md) | Steps, loops, checks and rubrics, and how they work together. |
| [Examples](examples/README.md) | A catalog of whole pipelines, and where each process comes from. |
| [API reference](docs/api/README.md) | Every call: what it takes, what it costs and when it raises an error. |
| [Deciders](docs/deciders.md) | Cheap, fast answers to fixed questions, for sorting and filtering many texts. |
| [Services](docs/services.md) | Work outside the sandboxes that you connect yourself, such as a renderer. |
| [Glossary](docs/glossary.md) | The one name we use for each concept. |

**Run it, and look at what came out.**

| Guide | What it covers |
| --- | --- |
| [Settings](docs/settings.md) | `minicomb.toml`, and what overrides what. |
| [Command line](docs/cli.md) | `run`, `resume`, `pause`, `show`, `export` and `providers`, and how to read their pages. |
| [Record](docs/record.md) | What a run saves, and the exact rules of resuming. |
| [Harbor](docs/harbor.md) | Running solvers at Harbor tasks. |

**Choose what it runs on, or write your own.**

| Guide | What it covers |
| --- | --- |
| [Providers](docs/providers/README.md) | The services that have the models: Vercel AI Gateway, OpenRouter, Amazon Bedrock, your [subscription plans](docs/providers/plans.md), or another proxy. |
| [Harnesses](docs/harnesses/README.md) | The programs that agents work with: Pi or Claude Code. |
| [Sandboxes](docs/sandboxes/README.md) | Where agents work: Docker, Modal or Sail. |
| [Plug-ins](docs/plugins.md) | How minicomb finds one of your own. |

To work on minicomb, start with [AGENTS.md](AGENTS.md). It is for people as well as agents. Minicomb is open source, under the [Apache License 2.0](LICENSE).
