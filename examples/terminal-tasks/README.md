# Terminal tasks

This pipeline takes a question about running servers from [Server Fault](https://serverfault.com). It builds a task around the same kind of problem: a machine that shows it, a request for help, a solution, and tests that use the repaired system.

From a question about a server that kept sending month-old mails, it built the mail machine of a dairy. Drivers report by mail how much milk they collected. Now some reports arrive again and again, others are lost, and the farms have to be paid.

## How it works

![From a question on a forum to a Harbor task: a judge sorts out questions, the author builds a machine with the problem and three versions of the request, and a solver's tries decide which one stays](flow.svg)

The three requests are for the same machine and the same tests, and each gives fewer hints. Of the requests left after the investigation, the one that is solved least often becomes the task. If all are always solved, the author makes the problem harder, once.

## Roles and models

| Role | What it does | Default model | Setting |
| --- | --- | --- | --- |
| Author | Writes the problem, the machine, the tests, the solution and the requests | `openai/gpt-6.2-sol` | `[agent.default]` |
| Judge | Labels the question, and scores what the author wrote | `google/gemini-4-neon` | `[llm.judge]` |
| Investigator | Finds out why the solver failed | `google/gemini-4-neon` | `[agent.investigator]` |
| Solver | Tries the task | `deepseek/deepseek-v4.1-flash-1214` | `[agent.solver]` |

If the investigator blames the wording, only that request is dropped. If the tests or the machine are at fault, the whole task is dropped.

Change a model in [`minicomb.toml`](minicomb.toml), or for one run with `--set llm.judge.model=vercel:vendor/model`. The solver decides which tasks are too easy.

## What else you can change

- **Inputs.** An input is a file with a question and its answers. Two are here, listed in [`inputs.json`](inputs.json). [The notes](NOTES.md#where-the-threads-come-from) say how to get 2,979 more from a public dump of the site.
- **Tries for each request.** `--set pipeline.tries=8`.
- **Rounds.** With `--set pipeline.rounds=1`, a task that is always solved is dropped at once.
- **Where it runs.** On Sail by default. For Docker or Modal, change `[sandbox.default]` and `[service.harbor.options]`, and take `SAIL_API_KEY` out of `pass_env`. Our last run was on Modal. We have not tried Docker here.

## Run it

You need a key for [Vercel AI Gateway](https://vercel.com/docs/ai-gateway) and one for [Sail](../../docs/setup/sandboxes/sail.md). Run these commands from this folder.

```sh
uv tool install "../..[harbor,sail]" --with "harbor[sail]"
export AI_GATEWAY_API_KEY=... SAIL_API_KEY=...
minicomb run pipeline.py:terminal_task -i inputs.json
minicomb show
minicomb export --to tasks/
```

A finished task is then in a folder such as `tasks/old-release/task-terminal-<id>/`. Beside it, `variants/` has all three requests, and `difficulty.json` how often each was solved. `month-old-mail` took 1 hour 39 minutes and about $10, because its first task was too easy and got a harder version.

## Source

Terminal-Gym, section 4.1.3 of [the report on MiniMax-M2](https://arxiv.org/abs/2605.26494), which made its tasks from Stack Overflow. The report describes the steps without prompts, so we adapt those of [SETA](https://github.com/camel-ai/seta), a similar process with open code. Most numbers are ours. [The notes](NOTES.md) say where they differ.

## Good to know

- **It keeps few tasks, but they can be hard.** With Claude Opus 5.6 as the author, one of four questions became a task, and the solver passed 1 of 4 tries. With the default models, `month-old-mail` was rejected once for an unfair test. The second time it became a task, and the solver passed 3 of 4 tries. [The notes](NOTES.md#what-our-runs-made) have more.
- **Few questions fit.** Many need a network, an account or a second machine, which a container does not have.
- **Do not collect posts from the site itself.** Its rules forbid that. [The notes](NOTES.md#where-the-threads-come-from) say which public dump we use.
- **A finished task is under [CC BY-SA](items/LICENSE.md),** like the posts, and has to name their authors. Its `SOURCE.md` does.
