# Program construction

This pipeline takes an open-source command-line program for AWS, pinned to a commit, and makes a task from it: "Here is the compiled program and a short guide. Write your own program that behaves the same." The tests run against [Floci](https://github.com/floci-io/floci), an emulator of AWS that starts without an account.

One task that it made asks the solver to rebuild [ssmsh](https://github.com/bwhaley/ssmsh), a shell for the Parameter Store of AWS. Its 15 tests compare what the solver's program prints, and what it leaves in the store.

## How it works

![From an open-source program to a Harbor task: a preparer makes it build, a curator writes a guide and tests from how it behaves, a judge reads them, and code runs the real program and three false ones](flow.svg)

What the tests expect comes from running the real program. If the program cannot run beside the emulator, the preparer says why, and no task is made. The three false programs are two that do nothing, and one that only calls the program it should replace.

## Roles and models

| Role | What it does | Default model | Setting |
| --- | --- | --- | --- |
| Preparer | Makes the program build, and shows it at work against the emulator | `us.anthropic.claude-opus-5-5` | `[agent.default]` |
| Curator | Runs the program to learn how it behaves, and writes the guide and the tests | the same | `[agent.default]` |
| Judge | Asks if the task is true to the program, covers it, tells right from wrong, and lets a solver find out all that is tested | the same | `[agent.default]` |

Change a model in [`minicomb.toml`](minicomb.toml), or for one run with `--set agent.curator.model=bedrock:...`.

## What else you can change

- **Inputs.** An input is one program, and two are here. To add yours, copy [`inputs/ssmsh/`](inputs/ssmsh) under another name. `seed.json` pins the repository and the commit, and `seed.md` says what the task is about. The program has to build into one Linux executable.
- **Attempts.** `attempts` in `[run]` is how often each agent may try, five by default.
- **Where it runs.** In Docker on your machine, with models on [Amazon Bedrock](../../docs/providers/bedrock.md).

## Run it

You need a Bedrock key, and Docker with at least 4 CPUs, 8 GB of memory and 30 GB of free disk. Install minicomb with the extra `harbor`. Then, from this folder:

```sh
export AWS_BEARER_TOKEN_BEDROCK=...
minicomb run pipeline.py:program_construction inputs/ssmsh/
minicomb show
minicomb export --to tasks
```

The result is in the folder `export/` of the item, in `tasks/`: the task in `task/`, and how it ended in `record.json`. Our last run took 22 minutes and $3, and the curator needed two attempts. In it, only the judge was the default model. The preparer and the curator were a cheaper one, GPT-6.2 Sol, so expect to pay more with the defaults.

## Source

Ours.

## Good to know

- **Nobody measures how hard the task is.** No solver takes part.
- **The task includes the compiled program,** so its licence has to let you pass that on.
- **A solver can run the real program but not read it,** because of the file's permissions. The tests run in a container of their own, which gets only the solver's folder.
- **The choice of the judge matters.** Another model in its place refused a task five times over rare wordings of error messages. That task passed the final trials when we ran them anyway.
- **We have run this version on Docker only with scripted agents,** and have not called Claude directly on Bedrock. Our last run was at Sail. It reached Claude, which was only the judge there, through a gateway.
