# Thread mining

Most threads of a forum are no use for a task. This pipeline reads threads about running servers, and rebuilds the problem of each good one on a machine. The others cost almost nothing, because a [decider](../../docs/write/deciders.md) reads every thread first.

From a thread about a cron job that needs 25 minutes to delete old PHP sessions, it made a theatre's ticket shop with 14,000 carts. The clean-up starts a program for each old cart, and the check gives it four seconds.

## How it works

![From a forum thread to a rebuilt problem: a decider answers three questions about the thread, an LLM reads it if the decider is not sure, a builder writes scripts, and code and a decider check them](flow.svg)

A decider says how likely a yes is. The thread is rejected if one yes is at 0.3 or less, and kept if each is at 0.7 or more. An LLM reads the others.

## Roles and models

| Role | What it does | Default model | Setting |
| --- | --- | --- | --- |
| Triage | Says how likely it is that a thread is fit | `typesafe-ai/jev-1.16.0` | `[decider.default]` |
| Second reader | Decides where triage is not sure | `google/gemini-4-neon` | `[llm.second_reader]` |
| Builder | Writes the scripts that break, check and repair a machine | `openai/gpt-6.2-sol` | `[agent.builder]` |
| Judge | Compares the scripts with the thread | the same as triage | `[decider.default]` |

Change a model in [`minicomb.toml`](minicomb.toml), or for one run with `--set agent.builder.model=vercel:vendor/model`.

## What else you can change

- **Inputs.** An input is the text of a thread. [`inputs.json`](inputs.json) lists 40, and the command below starts all of them. [Get the others](NOTES.md#where-the-threads-come-from) from a public dump.
- **What is worth a task.** [`pipeline.py`](pipeline.py) has the questions for the decider in plain words, and the limits `UNLIKELY` and `LIKELY`, which fit only this decider.
- **Where it runs.** On Sail by default. For Docker or Modal, change `[sandbox.default]`.

## Run it

You need keys for [Vercel AI Gateway](https://vercel.com/docs/ai-gateway) and [Sail](../../docs/setup/sandboxes/sail.md). Run this in this folder. If you copied it out of the clone, write the path of the clone in place of `../..`.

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
- **Run the scripts only on a machine that you can throw away.** An agent wrote them, and they run as root. Even `check.sh` can change the machine little by little. One that changes routes, a firewall or how names are resolved can cut an agent there off from its model.
- **The decider can be wrong.** [We compared it](NOTES.md#the-decider-beside-an-llm) with an LLM on 100 threads. It dropped one of the ten that the LLM would keep.
- **Do not collect posts from the site itself.** Its rules forbid that.
- **What comes out is under [CC BY-SA](LICENSE-threads.md),** like the threads, and has to name their authors. Each `thread.md` does.
