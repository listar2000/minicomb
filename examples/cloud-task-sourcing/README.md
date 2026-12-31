# Cloud task ideas

This pipeline takes a question about how a real system fails. It answers the question from public sources, and turns the answer into the idea for a programming task on [Floci](https://github.com/floci-io/floci), an emulator of AWS that starts without an account. It makes the idea, not the finished task. It is the example to read first, because it has a single step.

The input that is here asks what a leader can still do when it was paused for longer than its lease. One idea that came out: two workers share a lease in DynamoDB, the grader freezes one of them until the other has taken over, and the first may not overwrite anything when it wakes up. The fix that most people try first, a longer lease, would fail every time.

## How it works

![From a question to the idea for a task: the researcher reads and writes, code checks the quotes and what the emulator can do, and a judge scores the idea](flow.svg)

What a check or the judge finds is the researcher's next message. The checks in code cost nothing and come first, so the judge reads only what passed them. The idea needs 14 of the judge's 20 points, and at least 2 of 4 for each criterion.

## Roles and models

| Role | What it does | Default model | Setting |
| --- | --- | --- | --- |
| Researcher | Reads the sources, saves them, and writes the idea | `deepseek/deepseek-v4.1-flash-1214` | `[agent.default]` |
| Judge | Scores the idea: is it clear, true, hard, buildable and gradable? | the same | `[agent.default]` |

Change a model in [`minicomb.toml`](minicomb.toml), or for one run with `--set agent.default.model=vercel:vendor/model`. To give the judge its own, use `--set agent.judge.model=vercel:vendor/model`.

## What else you can change

- **Inputs.** An input is a file with a question and links to start from. One is here, listed in [`inputs.json`](inputs.json). Copy [`seeds/leader-lease.json`](seeds/leader-lease.json) under another name, change it, and add it to the list. A good question asks how something fails, and has at least one link where that is discussed.
- **The emulator.** [`emulator.json`](emulator.json) lists what works in Floci 2.2.0. Change it for a newer version, or for another emulator.
- **Attempts.** The researcher has up to five attempts. Change `attempts` under `[run]` in [`minicomb.toml`](minicomb.toml).
- **The judge's bar.** The criteria and the points are in [`pipeline.py`](pipeline.py).
- **Where it runs.** On Modal by default. With `--set sandbox.default.use=docker`, it runs on your machine and needs no Modal account.

## Run it

You need a key for [Vercel AI Gateway](https://vercel.com/docs/ai-gateway) and a [Modal](../../docs/setup/sandboxes/modal.md) account. Run these commands from this folder.

```sh
uv tool install "../..[modal]"
export AI_GATEWAY_API_KEY=... MODAL_TOKEN_ID=... MODAL_TOKEN_SECRET=...
minicomb run pipeline.py:find_task -i inputs.json
minicomb show
minicomb export --to ideas/
```

The idea is then in `ideas/leader-lease/`. Start with its `README.md`. Our last runs took 5 to 6 minutes and less than $0.10.

## Source

Ours.

## Good to know

- **Quotes are compared with the copy that the researcher saved,** not with the page itself. Open the addresses in `sources/` before you build on an idea.
- **Nobody has tried the idea.** That the emulator can do what it needs is looked up in a list, not tested.
- **By default the judge is the same model as the researcher,** so it may miss what the researcher missed.
