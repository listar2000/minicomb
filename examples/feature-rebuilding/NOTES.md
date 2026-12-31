# Notes on Feature rebuilding

For a reader who wants more than [the overview](README.md): each step, where we differ from the paper, the results of our runs, and what an input needs.

## The steps

1. **Design.** An agent explores the codebase, chooses a feature with public entry points, and removes it from `start/` so that a coherent project is left. It writes the statement in `instruction.md`, and `setup.sh`, which installs the dependencies. `feature.json` says what the statement leaves open, for those who write and judge the tests. Code checks that the image builds, that the project's remaining tests pass in it, and that each requirement is a sentence of the statement.
2. **Tests.** A second agent runs inputs on the original, records what comes out, and writes tests that name the requirements they cover. A third one reviews every assertion against the statement. It loosens what goes beyond it, and tightens what a wrong solution would pass. After both, the original has to pass and `start/` to fail.
3. **Environment.** A fourth agent looks for anything in the image that gives the removed code away. Code also searches the image for text files with half of the lines that were removed from a file. Then, in six fresh sandboxes, `start/` has to fail twice, and the original to pass four times.
4. **What solvers do.** An attacker gets the solver's environment and looks for a leak, and a judge checks its evidence. Then a solver tries the task four times. The judge reads the tests and each submission. If a test asks for more than the statement, lets a fault in ordinary use pass, or judged a trial wrongly, the task is thrown away. Last, the solver tries eight more times. The task is also thrown away if all of these trials pass, if none does, or if two or more failed the same test and the judge finds a fair reading of the statement that makes them right.

Within a stage, an agent may repair its work until the checks pass. After stage 3, nothing is repaired: a task that fails a gate is dropped, as in the paper.

[`pipeline.py`](pipeline.py) has the stages in this order, [`checks.py`](checks.py) what code decides, and [`prompts/`](prompts) what each agent is told.

## Where we differ from the paper

These are the main differences from section 3 of the [paper](https://arxiv.org/abs/2609.22068).

| In the paper | Here | Why |
| --- | --- | --- |
| The middle half of the tasks removes 66 to 305 lines (§3.5) | About 200 to 600 lines | The prompt asks for 70 to 300, but also for the most demanding feature |
| | Code checks that the image builds, that the other tests pass, and that each requirement is a sentence of the statement | It notices a broken start or an invented requirement |
| A second agent reviews every assertion (§3.2) | It also makes tests stricter, and may add an example to the statement | Most of its changes made a test stricter |
| An agent installs the dependencies later (§3.3) | The first agent writes `setup.sh` | Every check runs in the finished image |
| A reviewer looks for false passes and false failures (§3.4) | The same, but only ordinary use of the feature counts | Otherwise the judge always finds a fault |
| A frontier model tries eight times (§3.4) | A small, cheap model | To save money. To train a stronger model, set one in `[agent.solver]` |
| | The judge looks at tests that two or more of the eight failed | A mixed result can come from an unclear statement |

In a trial, a test without a result has failed, and one that `coverage.json` does not list throws the task away, unless the tests crashed. The solver and the tests have no network, so nobody can fetch the published project. The tests run where the solver worked, so a cheating solver could disturb them. Nothing checks for that.

Some rules in [`prompts/tests.md`](prompts/tests.md) and [`prompts/review.md`](prompts/review.md) come from the prompts of [Hugging Face's re-creation of CodeMidas](https://github.com/huggingface/Repo2RLEnv/tree/main/src/repo2rlenv/pipelines/recipes/codemidas) (Apache 2.0).

## What our runs made

On 2026-12-29 and 2026-12-30, with DeepSeek V4.1 Flash as the solver and the attacker. The first two rows are the default models, and their costs have our estimate for the trials and the sandboxes. The others had Claude Opus 5.6 as the author and GPT-6.2 Sol as the judge, and their costs are without the trials.

| Item | Feature | How it ended | Time | Cost |
| --- | --- | --- | --- | --- |
| `regexp-tree` | Modern regular expressions for old engines | Thrown away at the last look: the statement does not say that `dotAll` needs the flag `s`, and six of eight solvers read it literally | 40 min | $4.40 |
| `regexp-tree` | The flag `x`, for spaces and comments in a pattern | **A task.** 2 of the 8 last trials passed | 42 min | $5.00 |
| `csvq` | A `REPLACE` statement | Thrown away by the audit: no test notices that a completion is missing | 49 min | $4.98 |
| `octodns` | `PTR` records for reverse zones | Thrown away by the audit: all four trials passed and are wrong in a rare case | 39 min | $4.63 |
| `regexp-tree` | Named capturing groups | Thrown away by the audit: five tests want one spelling where others mean the same | 53 min | $6.65 |

**Only one of these five tasks was kept.** The paper also drops such tasks, but fewer: its audit kept 8,173 of 11,930, and the last gate 5,545 of these (Figure 1). Whether our judge is too strict or our tests are worse is open. If you need more tasks, start with more inputs, or let the reviewer see what the judge found.

An earlier version did not look at failures. It kept two tasks that were hard only because the statement left a point open. No attacker found a leak in any run.

## The inputs

An input is a file in `items/` with a repository, a commit, and the address and SHA-256 of GitHub's archive of it. The pipeline downloads it and checks the hash, so no foreign code lies here.

| Item | Codebase | Language | Licence |
| --- | --- | --- | --- |
| `csvq` | [mithrandie/csvq](https://github.com/mithrandie/csvq), SQL for CSV files | Go | MIT |
| `regexp-tree` | [DmitrySoshnikov/regexp-tree](https://github.com/DmitrySoshnikov/regexp-tree), a processor for regular expressions | JavaScript | MIT |

`octodns` in our runs was [octodns/octodns](https://github.com/octodns/octodns), DNS as code in Python.

The paper does not list its codebases. These three occur in [the tasks that Xiaomi released](https://huggingface.co/datasets/XiaomiMiMo/MiMo-V2.6-RL-oss). We chose the commits.

To add one, write another file and add it to [`inputs.json`](inputs.json). Every check builds the project again, so it should build and pass its tests offline within a few minutes on two CPUs. [`base/Dockerfile`](base/Dockerfile) has Go, Node.js, Python and C++. Add there what else a project needs. A finished task contains the code of its project, so the project's licence holds for it. `task.toml` names it.
