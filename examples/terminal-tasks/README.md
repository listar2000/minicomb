# Terminal tasks

This pipeline takes a question about servers from [Server Fault](https://serverfault.com). It builds a task around the same kind of problem: a machine that shows it, a request for help, a solution, and tests that use the repaired system.

From a question about a server that kept sending month-old mails, it built the mail machine of a dairy. Drivers report by mail how much milk they collected. Now some reports arrive again and again, and others are lost.

## How it works

![From a question on a forum to a Harbor task: a judge sorts out questions, the author builds a machine with the problem and three versions of the request, and a solver's tries decide which one stays](flow.svg)

The three requests are for the same machine and the same tests, and each gives fewer hints. The one that is solved least often becomes the task, unless the investigator blames its wording. If it blames the tests or the machine, the whole task is dropped.

## Roles and models

| Role | What it does | Default model | Setting |
| --- | --- | --- | --- |
| Author | Writes the problem, the machine, the tests, the solution and the requests | `openai/gpt-6.2-sol` | `[agent.default]` |
| Judge | Labels the question, and scores what the author wrote | `google/gemini-4-neon` | `[llm.judge]` |
| Investigator | Finds out why the solver failed | `google/gemini-4-neon` | `[agent.investigator]` |
| Solver | Tries the task | `deepseek/deepseek-v4.1-flash-1214` | `[agent.solver]` |

Change a model in [`minicomb.toml`](minicomb.toml), or for one run with `--set llm.judge.model=vercel:vendor/model`.

## What else you can change

- **Inputs.** An input is a file with a question and its answers. [`inputs.json`](inputs.json) lists two. [Get 2,979 more](NOTES.md#where-the-threads-come-from) from a public dump of the site.
- **Numbers.** `--set pipeline.tries=8` for the tries of each request. With `--set pipeline.rounds=1`, a task that is always solved is dropped at once.
- **Where it runs.** On Sail by default. For Docker or Modal, change `[sandbox.default]` and `[service.harbor.options]`, and take `SAIL_API_KEY` out of `pass_env`. We have tried Modal here, and not Docker.

## Run it

You need keys for [Vercel AI Gateway](https://vercel.com/docs/ai-gateway) and [Sail](../../docs/setup/sandboxes/sail.md). Run this in this folder. If you copied it out of the clone, write the path of the clone in place of `../..`.

```sh
uv tool install "../..[harbor,sail]" --with "harbor[sail]"
export AI_GATEWAY_API_KEY=... SAIL_API_KEY=...
minicomb run pipeline.py:terminal_task -i inputs.json
minicomb show
minicomb export --to tasks/
```

A finished task is then in a folder such as `tasks/month-old-mail/task-terminal-<id>/`. Beside it, `variants/` has all three requests, and `difficulty.json` how often each was solved. `month-old-mail` took 1 hour 39 minutes and about $10 on Modal, with one harder round.

## Source

Terminal-Gym, section 4.1.3 of [the report on MiniMax-M2](https://arxiv.org/abs/2605.26494), which made its tasks from Stack Overflow. The report has no prompts, so we adapt those of [SETA](https://github.com/camel-ai/seta), a similar process. Most numbers [are ours](NOTES.md#where-we-differ-from-the-sources).

## Good to know

- **It keeps few tasks.** With the default models, `month-old-mail` was rejected once and became a task the second time, on which the solver passed 3 of 4 tries. [Other models](NOTES.md#what-our-runs-made) made one task from four questions.
- **Few questions fit.** Many need a network, an account or a second machine.
- **Do not collect posts from the site itself.** Its rules forbid that.
- **A finished task is under [CC BY-SA](items/LICENSE.md),** like the posts, and has to name their authors. Its `SOURCE.md` does.
