<img src=".github/images/header.svg" alt="Minicomb" width="100%">

**Turn ideas into RL environments, benchmarks and datasets, automatically and at scale.**

Training and testing AI takes thousands of good tasks. Each one needs a real problem behind it, an environment that builds, a solution that works, and tests that wrong work cannot pass. People cannot write them fast enough. Agents can, but an agent that says it is done is often wrong.

Minicomb is a Python framework for pipelines in which AI agents do the work and your checks decide what is good enough. You write the production line once, run it on hundreds of inputs, and only what passed comes out.

> Minicomb is young and changes fast. Any release can break pipelines, settings and records that worked before. The [release notes](https://github.com/listar2000/minicomb/releases) say what changed.

## A first run

In this one, an agent plans a trip, code checks that no stop is missing, and a judge reads the plan. It cost us less than a cent. You need

- Linux or macOS, with Git and [uv](https://docs.astral.sh/uv/);
- [Docker](docs/setup/sandboxes/docker.md), on Linux 6.8 or newer. It gives the container in which agents work some extra rights. Without Docker, they can work in your account at [Modal or Sail](docs/setup/sandboxes/README.md);
- a key for [Vercel AI Gateway](https://vercel.com/docs/ai-gateway), or for [another service that runs models](docs/setup/providers/README.md).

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

`writer.work` is a loop. When the writer stops, the checks run, and what they find is its next message. If there are still problems after three attempts, the input is given up, with the reason.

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

**4. Write an input, and run.** Each file that you give is an item, and the pipeline finds it as `trip.json`:

```sh
mkdir trips
echo '{"days": 2, "stops": ["Castle", "Aquarium"]}' > trips/lisbon.json
minicomb run trips.py:day_plan trips/lisbon.json
```

**5. Look at what came out.**

```sh
minicomb export --to plans
cat plans/*/plan.md
minicomb show
```

`show` has a row for the item, under a [name](docs/run/cli.md#names) such as `happy-winter-horse`. `minicomb show happy-winter-horse` shows its attempts, and with a `1` at the end what happened in the first one. If there was a second, a check did its job. Only changes to `plan.md` are kept: if the agent edits `trip.json`, minicomb puts it back.

For several trips at once, type `trips/*.json`.

## What the checks are for

A [longer pipeline](docs/write/harbor.md#your-first-task) turns an idea into a programming task, and has a model try it four times. If every try passes, the author gets to make the task harder. In one of our runs, the idea was an invoice program whose totals are a few cents off, and Claude Haiku 5.5 had all three roles:

![The page of the item clever-amber-owl, which is done after 6:21, for $0.057, with a pass rate of 1.0. The author passed at once, and so did 4 of 4 trials of the solver. To make the task harder, the author took three attempts: one was not fair, one was not open, and the third passed. Again, 4 of 4 trials passed.](.github/images/show.svg)

The author added a trap with very large amounts. The judge sent it back twice: the tests checked something that the instruction did not ask for, and then the instruction gave the trap away. The author reported that the solvers' approach would now fail, but all four passed again. So the task is sound and still too easy, and you know that because the pipeline measured it.

## What you get

- **Anything that is files and can be checked:** RL environments and benchmarks for [Harbor](https://www.harborframework.com), datasets, reports, websites or ported code. The [catalog of examples](examples/README.md) has whole pipelines to copy and change. Most follow a process that a lab has published.
- **Your checks have the last word.** They are code, a judge that has to quote the files, or real trials.
- **It is still plain Python.** A pipeline is an async function over a folder. Loops, branches and working in parallel are Python's own.
- **It runs at scale.** Agents work in Docker on your machine, or in many sandboxes at once at [Modal](docs/setup/sandboxes/modal.md) or [Sail](docs/setup/sandboxes/sail.md).
- **Finished work is kept.** After a crash or Ctrl-C, [`minicomb resume`](docs/run/record.md#resuming) goes on from there. The record shows every version of the files, what the checks found and, when available, the agent's session.
- **Any model.** The settings choose the model of each role, its [provider](docs/setup/providers/README.md) and the [harness](docs/setup/harnesses/README.md). It can also be your own [subscription plan](docs/setup/providers/plans.md), such as ChatGPT.

## Read on

[Under the hood](docs/write/under-the-hood.md) is the page to read after your first run. It says what happens while a pipeline runs, and what that means for how you write one. [The index](docs/README.md) has all guides.

To work on minicomb, start with [AGENTS.md](AGENTS.md). It is for people as well as agents. Minicomb is open source, under the [Apache License 2.0](LICENSE).
