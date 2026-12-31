# Documentation

If you are new, start with [a first run](../README.md#a-first-run) and then read [Under the hood](write/under-the-hood.md). The [glossary](glossary.md) has the one name we use for each concept.

## Write a pipeline

| Page | What it covers |
| --- | --- |
| [Under the hood](write/under-the-hood.md) | What happens while a pipeline runs: where the files are, what an agent remembers, what survives a crash. And what that means for how you write one. |
| [Pipelines](write/pipelines.md) | Steps, loops, checks and rubrics, and how they work together. |
| [Deciders](write/deciders.md) | Cheap, fast answers to fixed questions, for sorting and filtering many texts. |
| [Services](write/services.md) | Work outside the sandboxes that you connect yourself, such as a renderer. |
| [Harbor](write/harbor.md) | Making Harbor tasks, and running solvers at them. |
| [Examples](../examples/README.md) | A catalog of whole pipelines, and where each process comes from. |

## Run it, and look at what came out

| Page | What it covers |
| --- | --- |
| [Command line](run/cli.md) | All commands, how to [try a pipeline cheaply](run/cli.md#trying-a-pipeline), and how to read what `show` prints. |
| [Settings](run/settings.md) | `minicomb.toml`: models, limits and keys, also a key for an agent. |
| [Record](run/record.md) | Where the results are, how a run goes on after a stop, and how to give a rejected item another chance. |

## Choose what it runs on, or write your own

| Page | What it covers |
| --- | --- |
| [Providers](setup/providers/README.md) | The services that have the models: Vercel AI Gateway, OpenRouter, Amazon Bedrock, your [subscription plans](setup/providers/plans.md), or another proxy. |
| [Harnesses](setup/harnesses/README.md) | The programs that agents work with: Pi or Claude Code. |
| [Sandboxes](setup/sandboxes/README.md) | Where agents work: Docker, Modal or Sail. |
| [Plug-ins](setup/README.md) | What these three have in common, and how minicomb finds one of your own. |

## Look up a call

The [API reference](api/README.md) has every call: what it takes, what it costs and when it raises an error. `minicomb api` shows the same in a terminal.

[GitHub](https://github.com/listar2000/minicomb/releases) has the release notes of each version.
