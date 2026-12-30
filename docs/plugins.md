# Plug-ins

Minicomb reaches everything outside it through plug-ins, and you choose them in the [settings](settings.md). This page says what they have in common, and how to use one of your own.

| Kind | What it does | Built in | Write your own |
| --- | --- | --- | --- |
| [Harness](harnesses/README.md) | Lets a model work in a sandbox. | [`pi`](harnesses/pi.md), [`claude-code`](harnesses/claude-code.md) | [Guide](harnesses/custom.md) |
| [Endpoint](providers/README.md) | Sends an LLM's requests to a provider. | One for any OpenAI-compatible API, which [`vercel`](providers/vercel.md), [`bedrock`](providers/bedrock.md) and [`proxy`](providers/proxy.md) use | [Guide](providers/custom.md) |
| [Sandbox provider](sandboxes/README.md) | Creates sandboxes that run commands and copy folders. | [`docker`](sandboxes/docker.md), [`modal`](sandboxes/modal.md), [`sail`](sandboxes/sail.md) | [Guide](sandboxes/custom.md) |
| Trial runner | Runs and grades Harbor tasks. | [`harbor`](harbor.md) | `TrialRunner` in [`protocols.py`](../src/minicomb/protocols.py) |

A pipeline never names a plug-in, and the rest of minicomb works the same with each. What is special about one is on its own page.

A [service](services.md) is something else: work outside the sandboxes that a pipeline calls by its name, because each service returns something of its own.

## Use your own

A plug-in is a class with the attributes and methods of its protocol in [`protocols.py`](../src/minicomb/protocols.py), whose docstrings are the specification. It has no base class and is registered nowhere. You name it in the settings as `module:Class`, and minicomb itself stays as it is. The module can be a file next to the pipeline's, or in any package that is installed beside minicomb.

| Kind | Where you name it | What minicomb calls it with |
| --- | --- | --- |
| Harness | `harness` in `[agent.<name>]` | Nothing. An agent's `options` are for the program that the harness runs, and its script gets them. |
| Endpoint | `use` in `[provider.<name>]` | `url`, `key` and the table's `options`. It has to keep `url` and `key` as attributes, because an agent's harness gets them. |
| Sandbox provider | `use` in `[sandbox.<name>]` | The table's `options`. |
| Trial runner | `use` in `[trials]` | The table's `options`. If its `pass_env` names variables, also `env`, with their values. |

For example, `use = "my_plugins:Machines"` with `options = { size = "small" }` becomes `Machines(size="small")`, once in each run. Without a `url` in the settings, an endpoint of your own gets an empty one, and without a `key_env`, its `key` is None.

`minicomb run --dry` finds a mistake in the name of a sandbox provider, but not in that of your own endpoint, harness or trial runner. That shows only when the first item needs it. The same goes for settings that your plug-in cannot work with: raise `minicomb.SettingsError` for them.

## Errors and retries

Raise `minicomb.TransientError` for a fault that may go away, and minicomb retries. Do not retry inside a plug-in, because the page of the run could not show it. Minicomb retries creating a sandbox, copying folders, a reply, a completion, a trial run and a whole [`ws.run`](pipelines.md#running-commands), so a command may run twice when its machine or the connection failed. It never repeats a single `exec`.

There are two exceptions, because minicomb can only repeat the whole:

- A harness that runs someone else's program may let that program repeat a single request a few times. Minicomb would repeat the whole reply, which is many requests. The files stay, but the agent forgets all that it learned in the reply.
- A trial runner repeats a single trial that its platform spoiled. Minicomb would run all the trials again.
