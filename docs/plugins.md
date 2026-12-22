# Plug-ins

For anyone connecting minicomb to another service. There are four kinds, each a small class in [`protocols.py`](../src/minicomb/protocols.py), whose docstrings are the specification.

| Kind | Built in | What it does |
| --- | --- | --- |
| Sandbox provider | `docker`, `modal` | Creates sandboxes that run commands and copy folders. |
| Endpoint | `openai` | Answers completion requests. |
| Harness | `basic`, `claude-code` | Lets a model work in a sandbox. |
| Trial runner | `harbor` | Runs and grades Harbor tasks. |

To use your own, name it in the settings:

```toml
[sandbox.default]
use = "my_package.firecracker:Provider"
options = { region = "eu" }
```

Minicomb calls `Provider(region="eu")` once in each run. An endpoint also gets `url` and `key`. A harness gets nothing here: it finds the agent's `options` in its settings, and passes them on to the model.

Raise `TransientError` for a fault that may go away, and minicomb retries. Do not retry inside a plug-in, because the display could not show it. Minicomb retries creating a sandbox, copying folders, opening a harness, a turn, a completion and a trial run, but never a command in a sandbox.

A harness decides where the key goes. `basic` runs its loop on your machine, so the sandbox never holds a key. It cuts the middle out of a command's output when that is very long. `claude-code` runs in the sandbox and needs the key there, so its agent could read it.

`tests/live/test_sandbox.py` checks any sandbox provider against the protocol. Run it on yours first.
