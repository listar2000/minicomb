# Notes on Feature rebuilding

The details behind [the overview](README.md).

## The steps

What [the picture](README.md#how-it-works) leaves out:

- **Design.** The feature has public entry points, and what is left in `start/` is a coherent project. The statement is in `instruction.md`, and each requirement has to be a sentence of it. `feature.json` says what it leaves open.
- **Tests.** Each names the requirements that it covers. The reviewer loosens what goes beyond the statement, and tightens what a wrong solution would pass. After both, the original has to pass and `start/` to fail.
- **Cleaning.** Code also searches the image for text files with half of the lines that were removed from a file. In the fresh sandboxes, `start/` has to fail twice, and the original to pass four times.
- **The first four tries.** The judge reads the tests and each submission. It is a fault if a test asks for more than the statement, lets a mistake in ordinary use pass, or judged a trial wrongly.
- **The last eight.** If two or more failed the same test, and the judge finds a fair reading of the statement that makes them right, that is a fault too.

In a trial, a test without a result has failed. One that `coverage.json` does not list throws the task away, unless the tests crashed. The solver and the tests have no network, so nobody can fetch the published project.

## Where we differ from the paper

These are the main differences from section 3 of the [paper](https://arxiv.org/abs/2609.22068).

| In the paper | Here | Why |
| --- | --- | --- |
| The middle half of the tasks removes 66 to 305 lines (§3.5) | About 200 to 600 lines | The prompt asks for 70 to 300, but also for the most demanding feature |
| A second agent reviews every assertion (§3.2) | It also makes tests stricter, and may add an example to the statement | Most of its changes made a test stricter |
| An agent installs the dependencies later (§3.3) | The designer writes `setup.sh`, and code checks the design | Every check runs in the finished image, and a broken start or an invented requirement is noticed |
| A reviewer looks for false passes and false failures (§3.4) | The same, but only ordinary use of the feature counts | Otherwise the judge always finds a fault |
| A frontier model tries eight times (§3.4) | A small, cheap model | To save money. To train a stronger model, set one in `[agent.solver]` |
| | The judge looks at tests that two or more of the eight failed | A mixed result can come from an unclear statement. Without this, two tasks were kept that were hard only for that reason |

Some rules in [`prompts/tests.md`](prompts/tests.md) and [`prompts/review.md`](prompts/review.md) come from the prompts of [Hugging Face's re-creation of CodeMidas](https://github.com/huggingface/Repo2RLEnv/tree/main/src/repo2rlenv/pipelines/recipes/codemidas) (Apache 2.0).

## What our runs made

On 2026-12-29 and 2026-12-30, with DeepSeek V4.1 Flash as the solver and the attacker. The first two rows are the default models, and their costs have our estimate for the trials and the sandboxes. The others had Claude Opus 5.6 as the author and GPT-6.2 Sol as the judge, and their costs are without the trials.

| Item | Feature | How it ended | Time | Cost |
| --- | --- | --- | --- | --- |
| `regexp-tree` | Modern regular expressions for old engines | Thrown away at the last look, because the statement does not say that `dotAll` needs the flag `s`, and six of eight solvers read it literally | 40 min | $4.40 |
| `regexp-tree` | The flag `x`, for spaces and comments in a pattern | **A task.** 2 of the 8 last trials passed | 42 min | $5.00 |
| `csvq` | A `REPLACE` statement | Thrown away by the judge after four trials: no test notices that a completion is missing | 49 min | $4.98 |
| `octodns` | `PTR` records for reverse zones | The same: all four trials passed and are wrong in a rare case | 39 min | $4.63 |
| `regexp-tree` | Named capturing groups | The same: five tests want one spelling where others mean the same | 53 min | $6.65 |

**The paper also drops such tasks, but fewer:** its audit kept 8,173 of 11,930, and the last gate 5,545 of these (Figure 1). Whether our judge is too strict or our tests are worse is open. No attacker found a leak in any run. If you need more tasks, start with more inputs, or let the reviewer see what the judge found.

## The inputs

An input has the address and SHA-256 of GitHub's archive of a commit. The pipeline downloads it and checks the hash, so no foreign code lies here.

| Item | Codebase | Language | Licence |
| --- | --- | --- | --- |
| `csvq` | [mithrandie/csvq](https://github.com/mithrandie/csvq), SQL for CSV files | Go | MIT |
| `regexp-tree` | [DmitrySoshnikov/regexp-tree](https://github.com/DmitrySoshnikov/regexp-tree), a processor for regular expressions | JavaScript | MIT |

`octodns` in our runs was [octodns/octodns](https://github.com/octodns/octodns), DNS as code in Python. The paper does not list its codebases, but these three occur in [the tasks that Xiaomi released](https://huggingface.co/datasets/XiaomiMiMo/MiMo-V2.6-RL-oss). We chose the commits.

To add one, write another file and add it to [`inputs.json`](inputs.json). Every check builds the project again, so it should build and pass its tests offline within a few minutes on two CPUs. The `task.toml` of a finished task names the project's licence, which holds for the task too.
