# Business apps

From a paragraph describing a business app, this pipeline builds a working copy with a database and up to ten tasks. The solver operates the app from the command line. Code checks the resulting database or answer.

One insurance task asks, "Karim Doyle and I have agreed on 9,400 in total for the collision damage to his delivery van, with the deductible already taken off. Please pay him what is still missing from that by check as a negotiated settlement, and close the claim."

## How it works

![From the description of an app to Harbor tasks: the author writes requests, a database, the app and the tests, code checks each, Harbor tries a solution and a near miss, and a solver tries the tasks](flow.svg)

Without seeing the tests, one session writes a solution and a near miss with one plausible mistake. The tests must accept the solution and refuse the near miss. If checks fail, one last session sees everything and can repair the request, solution, near miss and tests together.

## Roles and models

| Role | What it does | Default model | Setting |
| --- | --- | --- | --- |
| Author | Builds the app and writes the tasks | `openai/gpt-6.2-sol` | `[agent.default]` |
| Solver | Tries the finished tasks | `deepseek/deepseek-v4.1-flash-1214` | `[agent.solver]` |

Change a model in [`minicomb.toml`](minicomb.toml), or for one run with `--set agent.default.model=vercel:vendor/model`.

## What else you can change

- **Inputs.** [`inputs.json`](inputs.json) lists two apps. Copy [one](items/contracts.json) and change its name and description. [The source data](https://huggingface.co/datasets/Snowflake/AgentWorldModel-1K) lists 1,000 apps.
- **Tasks for each app.** `--set pipeline.requests=5`.
- **Tries of the solver.** `--set pipeline.tries=4`.
- **Machine size.** An app's agents share one machine (`cpus = 8`, `memory_mb = 4096`). Use fewer processors to fit more apps on your Sail plan. Memory use peaked at 1.4 GB with five tasks at once and 2.8 GB with `--set pipeline.at_once=10`.
- **Where it runs.** Sail by default. For Docker or Modal (both untried here), change `[sandbox.default]` and `[service.harbor.options]` and remove `SAIL_API_KEY` from `pass_env`.

## Run it

You need a key for [Vercel AI Gateway](https://vercel.com/docs/ai-gateway) and one for [Sail](../../docs/sandboxes/sail.md). Run these commands from this folder.

```sh
uv tool install "../..[harbor,sail]" --with "harbor[sail]"
export AI_GATEWAY_API_KEY=... SAIL_API_KEY=...
minicomb run pipeline.py:build_app -i inputs.json
minicomb show
minicomb export --to tasks/
```

Look for folders like `tasks/contracts/task-03-<name>-<id>/`. The solver's results go into `report.json` for information only. Ten tasks took 23 to 34 minutes and $3 to $3.60 with the default models.

## Source

[Agent World Model](https://arxiv.org/abs/2602.10090) by Snowflake AI Research and UNC-Chapel Hill made 1,000 apps and 10,000 training tasks. We follow its steps through the tests, with our own prompts, then [prove each task in Harbor](NOTES.md).

## Good to know

- **The tasks are easy.** The solver passed all 114 tries in our [last five runs](NOTES.md#what-our-runs-made).
- **Tests can be too strict.** Three of 20 once refused a harmless note. We changed the prompt but haven't measured the effect.
- **One author can repeat a misunderstanding** across the app, tasks and tests without Harbor catching it.
- **With the default author** we ran one input in full four times and the other with four tasks.
