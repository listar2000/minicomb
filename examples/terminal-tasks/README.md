# Terminal tasks

From a [Server Fault](https://serverfault.com) question, this pipeline builds a machine with a similar problem, a request for help, a solution and tests of the repair.

A question about month-old emails became a task at a dairy. Drivers report milk collections by mail. Some reports arrive repeatedly, others disappear, and the farms need paying.

## How it works

![From a question on a forum to a Harbor task: a judge sorts out questions, the author builds a machine with the problem and three versions of the request, and a solver's tries decide which one stays](flow.svg)

Three requests share the same machine and tests but give fewer and fewer hints. The investigator can drop one variant for unclear wording or the whole task for faulty tests or a broken environment. The fair variant solved least often wins, but if every fair variant passes every time, the author makes the problem harder once.

## Roles and models

| Role | What it does | Default model | Setting |
| --- | --- | --- | --- |
| Author | Writes the problem, the machine, the tests, the solution and the requests | `openai/gpt-6.2-sol` | `[agent.default]` |
| Judge | Labels the question, and scores what the author wrote | `google/gemini-4-neon` | `[llm.judge]` |
| Investigator | Finds out why the solver failed | `google/gemini-4-neon` | `[agent.investigator]` |
| Solver | Tries the task | `deepseek/deepseek-v4.1-flash-1214` | `[agent.solver]` |

Change a model in [`minicomb.toml`](minicomb.toml), or for one run with `--set llm.judge.model=vercel:vendor/model`.

## What else you can change

- **Inputs.** [`inputs.json`](inputs.json) lists two files, each with a question and its answers. [The notes](NOTES.md#where-the-threads-come-from) explain how to get 2,979 more.
- **Tries for each request.** `--set pipeline.tries=8`.
- **Rounds.** `--set pipeline.rounds=1` drops easy tasks immediately.
- **Where it runs.** On Sail by default. For Docker or Modal, change `[sandbox.default]` and `[service.harbor.options]`, and take `SAIL_API_KEY` out of `pass_env`. Our last run was on Modal. We have not tried Docker here.

## Run it

You need a key for [Vercel AI Gateway](https://vercel.com/docs/ai-gateway) and one for [Sail](../../docs/sandboxes/sail.md). Run these commands from this folder.

```sh
uv tool install "../..[harbor,sail]" --with "harbor[sail]"
export AI_GATEWAY_API_KEY=... SAIL_API_KEY=...
minicomb run pipeline.py:terminal_task -i inputs.json
minicomb show
minicomb export --to tasks/
```

Look for `tasks/old-release/task-terminal-<id>/`, with all three requests in `variants/` and their pass rates in `difficulty.json` beside it. Including a harder round, `month-old-mail` took 99 minutes and about $10.

## Source

Terminal-Gym, section 4.1.3 of [the report on MiniMax-M2](https://arxiv.org/abs/2605.26494), which made its tasks from Stack Overflow. The report describes the steps without prompts, so we adapt those of [SETA](https://github.com/camel-ai/seta), a similar process with open code. Most numbers are ours. [The notes](NOTES.md) say where they differ.

## Good to know

- **Few tasks survive.** An unfair test ruled out `month-old-mail` once. On the [next run](NOTES.md#what-our-runs-made), the solver passed 3 of 4 tries.
- **Many questions need a network, an account or a second machine** unavailable in the container.
- **Do not collect posts from the site itself.** Its rules forbid that. [The notes](NOTES.md#where-the-threads-come-from) say which public dump we use.
- **A finished task is under [CC BY-SA](items/LICENSE.md),** like the posts, and has to name their authors. Its `SOURCE.md` does.
