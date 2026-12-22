# Finding cloud tasks

This pipeline takes a question about how a real system fails, such as "what can a leader still do after it lost its lease?". It answers the question from public sources and turns the answer into the idea for a programming task that runs on [Floci](https://github.com/floci-io/floci), an emulator of AWS that starts without an account.

It shows a loop in which code checks what code can check, and a judge reads only what passed.

## Run it

Its agents work with Pi, so [install that](../../docs/harnesses/pi.md#install) first. Then, from this folder, with a key for [Vercel AI Gateway](https://vercel.com/docs/ai-gateway) and a [Modal](https://modal.com) account:

```sh
export AI_GATEWAY_API_KEY=... MODAL_TOKEN_ID=... MODAL_TOKEN_SECRET=...
minicomb run pipeline.py:find_task seeds/ --out runs/first
minicomb show runs/first
```

The result is in `runs/first/results/leader-lease/`. Start with its `README.md`.

To use another model, endpoint or sandbox, change [`minicomb.toml`](minicomb.toml). With `use = "docker"`, the sandbox runs on your machine and needs no Modal account.

## How it works

One agent does the research, as [`research.md`](research.md) tells it. It has five attempts. After each one, these run in order, and what they find is the agent's next message:

1. `seed.json` and `emulator.json` are as they were, because the later checks rely on them.
2. `idea.json` has the format in [`idea.schema.json`](idea.schema.json).
3. Each quote in it is in the source it names, and each source has its address and is quoted.
4. The task uses only what works in the emulator, as [`emulator.json`](emulator.json) lists it.
5. A judge scores the idea on five criteria. It needs 14 of 20 points, and at least 2 for each.

The first four are code and cost nothing, so the judge reads only what passed them. They compare a quote with the copy that the agent saved, not with the page itself. Open the addresses in `sources/` before you build on an idea.

## Ask your own question

Copy `seeds/leader-lease/` under another name and change its [`seed.json`](seeds/leader-lease/seed.json). A good question asks how something fails, and has at least one link where that is discussed.

[`emulator.json`](emulator.json) describes Floci 2.2.0. To build tasks for a newer version, or for another emulator such as [LocalStack](https://docs.localstack.cloud/aws/getting-started/auth-token/), which needs a token to start, change that file.
