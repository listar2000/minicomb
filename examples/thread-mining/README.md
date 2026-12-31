# Thread mining

Most threads of a forum are no use for a task: someone asks for advice, or never finds the cause. This pipeline reads threads about running servers, and rebuilds the problem of each good one on a machine. The others cost almost nothing, because a [decider](../../docs/write/deciders.md) reads every thread first.

From a thread about a cron job that needs 25 minutes to delete old PHP sessions, it made a theatre's ticket shop with 14,000 carts. The clean-up of old carts starts a program for every single one, and the check gives it four seconds.

## How it works

![From a forum thread to a rebuilt problem: a decider answers three questions about the thread, an LLM reads it if the decider is not sure, a builder writes scripts, and code and a decider check them](flow.svg)

A decider says how likely a yes is. An LLM reads the thread only if that lies in between.

## Roles and models

| Role | What it does | Default model | Setting |
| --- | --- | --- | --- |
| Triage | Says how likely it is that a thread is fit | `typesafe-ai/jev-1.16.0` | `[decider.default]` |
| Second reader | Decides where triage is not sure | `google/gemini-4-neon` | `[llm.second_reader]` |
| Builder | Writes the scripts that break, check and repair a machine | `openai/gpt-6.2-sol` | `[agent.builder]` |
| Judge | Compares the scripts with the thread | the same as triage | `[decider.default]` |

Change a model in [`minicomb.toml`](minicomb.toml), or for one run with `--set agent.builder.model=vercel:vendor/model`.

## What else you can change

- **Inputs.** An input is the text of a thread. [`inputs.json`](inputs.json) has 40, drawn at random from 2,981. [Get the others](NOTES.md#where-the-threads-come-from).
- **What is worth a task.** The questions for the decider are in [`pipeline.py`](pipeline.py), in plain words.
- **The limits.** `UNLIKELY` and `LIKELY`, in the same file, fit only this decider.
- **Where it runs.** On Sail by default. For Docker or Modal, change `[sandbox.default]`.

## Run it

You need a key for [Vercel AI Gateway](https://vercel.com/docs/ai-gateway) and one for [Sail](../../docs/setup/sandboxes/sail.md). Run these commands from this folder.

```sh
uv tool install "../..[sail]"
export AI_GATEWAY_API_KEY=... SAIL_API_KEY=...
minicomb run pipeline.py:mine_thread -i inputs.json
minicomb show
minicomb export --to problems/
```

`problems/<ID>/` has the thread and three scripts: `break.sh` makes a machine with the problem, `check.sh` tells whether it works, and `repair.sh` puts it right. Of the 40 threads, our run rebuilt 7 and rejected 33, and `show` says why. It took 12 minutes, and $1.12 without the machines.

## Source

Ours. The threads are from [Server Fault](https://serverfault.com).

## Good to know

- **A rebuilt problem is not a task yet.** It still needs an instruction and tests, as in [Terminal tasks](../terminal-tasks/README.md).
- **Run the scripts only on a machine that you can throw away.** An agent wrote them. They run as root, and even `check.sh` can change the machine little by little.
- **The decider can be wrong.** [We compared it](NOTES.md#the-decider-beside-an-llm) with an LLM on 100 threads. It dropped one of the ten that the LLM would keep.
- **Do not collect posts from the site itself.** Its rules forbid that. We use [a public dump](NOTES.md#where-the-threads-come-from).
- **What comes out is under [CC BY-SA](LICENSE-threads.md),** like the threads, and has to name their authors. Each `thread.md` does.
