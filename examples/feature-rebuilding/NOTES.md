# Notes on Feature rebuilding

For a reader who wants more than [the overview](README.md): each step, a comparison with the paper, the results of our runs, and what an input needs.

## The steps

1. **Design.** An agent explores the codebase, chooses a feature with public entry points, and removes it from `start/` so that a coherent project is left. It writes the statement in `instruction.md`, and `setup.sh`, which installs the dependencies. `feature.json` says what the statement leaves open, for those who write and judge the tests. Code checks that the image builds, that the project's remaining tests pass in it, and that each requirement is a sentence of the statement.
2. **Tests.** A second agent runs inputs on the original, records what comes out, and writes tests that name the requirements they cover. A third one reviews every assertion against the statement. It loosens what goes beyond it, and tightens what a wrong solution would pass. After both, the original has to pass and `start/` to fail.
3. **Environment.** A fourth agent looks for anything in the image that gives the removed code away. Code also searches the image for text files with half of the lines that were removed from a file. Then, in six fresh sandboxes, `start/` has to fail twice, and the original to pass four times.
4. **What solvers do.** An attacker gets the solver's environment and looks for a leak, and a judge checks its evidence. Then a solver tries the task four times. The judge reads the tests and each submission. If a test asks for more than the statement, lets a fault in ordinary use pass, or judged a trial wrongly, the task is thrown away. Last, the solver tries eight more times. The task is also thrown away if all of these trials pass, if none does, or if two or more failed the same test and the judge finds a fair reading of the statement that makes them right.

Within a stage, an agent may repair its work until the checks pass. After stage 3, nothing is repaired: a task that fails a gate is dropped, as in the paper.

[`pipeline.py`](pipeline.py) has the stages in this order, [`checks.py`](checks.py) what code decides, and [`prompts/`](prompts) what each agent is told.

## What comes from the paper, and what is ours

| In the paper | Here | Why it differs |
| --- | --- | --- |
| §3.1: an agent finds a feature with public entry points, removes the core, and adjusts the rest to a coherent starting point | The same, but our features are larger: about 200 to 600 lines. The middle half of the paper's tasks has 66 to 305 (§3.5) | The prompt asks for 70 to 300 lines, but also for the most demanding feature |
| §3.1: the statement gives inputs, behaviour and interfaces, not helpers or algorithms | The same | |
| | The image has to build, the project's other tests have to pass, and each requirement has to be a sentence of the statement | Ours, so that code notices a broken start or an invented requirement |
| §3.2: tests from running the reference, each with the requirement it covers | The same. Where the original contradicts the statement, the tester corrects it or lists the case as open | The correction and the list are ours |
| §3.2: a second agent reviews every assertion. One that needs a private symbol and has no substitute rejects the task | The same. The reviewer also makes tests stricter, and may add an example to the statement | Ours: most of its changes made a test stricter |
| §3.3: a uniform base image, in which an agent installs the dependencies | One [`base/Dockerfile`](base/Dockerfile) for all tasks. The first agent writes `setup.sh` | Every check runs in the finished image, so it is needed from the start |
| §3.3: compiled output, caches, leftovers and the feature's own tests are removed | The same. The image is built from `start/` only, and code searches it | The search is ours. It skips generated files and does not look into archives |
| §3.3: two runs of the start fail, four of the reference pass, all in fresh containers | The same | |
| §3.4: adversarial rollouts look for leaks, and a review confirms them | One trial | The paper gives no number |
| §3.4: a coding agent tries four times. A reviewer looks for false passes, false failures, and tests that do not match the statement | The same, but only ordinary use of the feature counts | Ours. Otherwise the judge always finds a fault |
| §3.4: a frontier model tries several times (eight in Figure 1), and only tasks with a pass and a fail stay | Eight trials of a small, cheap model | To save money. For tasks to train a stronger model, set one in `[agent.solver]` |
| | The judge looks at tests that two or more of the eight failed | Ours: a mixed result can come from an unclear statement |

Harbor's checks of a task's format are ours too. In a trial, a test without a result has failed, and one that `coverage.json` does not list throws the task away, unless the tests crashed. The solver and the tests have no network, so nobody can fetch the published project. The tests run where the solver worked, so a cheating solver could disturb them. Nothing checks for that.

Some rules in [`prompts/tests.md`](prompts/tests.md) and [`prompts/review.md`](prompts/review.md) come from the prompts of [Hugging Face's re-creation of CodeMidas](https://github.com/huggingface/Repo2RLEnv/tree/main/src/repo2rlenv/pipelines/recipes/codemidas) (Apache 2.0).

## What our runs made

All runs were on 2026-12-29, except for the last one with the default models, a day later. DeepSeek V4.1 Flash was the solver and the attacker. The two runs with the default models and the one with Claude Opus 5.6 below had the stages as they are here.

**With the default models,** GPT-6.2 Sol as the author and Gemini 4 Neon as the judge, we ran only `regexp-tree`, twice. The first run took 40 minutes and about $4.40, of which $2.65 for the judge. The sum has our estimate of $0.59 for the trials and the sandboxes. The task, rewriting modern regular expressions for old engines, went through the audit, and 2 of the 8 last trials passed. Then the look at failures threw it away, and we agree: the statement says that `dotAll` "replaces wildcard dots", and does not say that this needs the flag `s`. Six of the eight solvers read it literally. The second run, a day later, took 42 minutes and about $5.00, and finished a task: the flag `x`, which lets a pattern have spaces and comments. Again 2 of the 8 last trials passed. Most of the others take the spaces out before they read the pattern, so that `\1 0` becomes `\10`.

**With Claude Opus 5.6 as the author and GPT-6.2 Sol as the judge,** we ran three items for about $18.10, with an estimate of $1.87 for the trials and the sandboxes. All three went as far as the audit, and it threw them away:

| Item | Feature | Trials passed | What the judge found | Time | Cost |
| --- | --- | --- | --- | --- | --- |
| `csvq` | A `REPLACE` statement | 3 of 4 | The three that passed offer no completion after `JOIN ... USING (id)`, and no test notices. A test also wants the key columns in a form that the statement does not name | 49 min | $4.98 |
| `octodns` | `PTR` records for reverse zones, made from the other records | 4 of 4 | All four are wrong in a rare case, such as a wildcard and a name that share an address but not their time to live, and no test notices | 39 min | $4.63 |
| `regexp-tree` | Named capturing groups | 3 of 4 | Five tests want one spelling of a regular expression where others mean the same | 53 min | $6.65 |

The costs in the table are without the trials. So the pipeline runs from end to end, but **only one of these five tasks was kept,** the last one with the default models. The judge is asked for any fault in ordinary use, and with a description of a page it finds one. The paper also drops such tasks, but fewer: its audit kept 8,173 of 11,930, and the last gate 5,545 of these (Figure 1). Whether our judge is too strict or our tests are worse is open. If you need more tasks, start with more inputs, or let the reviewer see what the judge found.

**Before that,** we ran the same three items twice with an earlier version, for about $33.75. It had a more lenient audit and no look at failures. It kept two of the five that ran to the end, `REPLACE` for `csvq` and named groups for `regexp-tree`, and **neither should be used as it is.** In 13 of the 15 trials that failed, the only thing wrong is a point that the statement does not settle:

- `csvq` asks for a help text "written like" that of `INSERT`, which says `column_name`. The test wants `key_column_name`. No trial failed on the query itself.
- `regexp-tree` says that a name is a JavaScript identifier, and then that an escape "may stand for any character". The test wants a group named `;`, which JavaScript refuses.

That is why the present version looks at the failures. In all runs, no attacker found a leak.

## The inputs

An item is a `source.json` with a repository, a commit, and the address and SHA-256 of GitHub's archive of it. The pipeline downloads it and checks the hash, so no foreign code lies here.

| Item | Codebase | Language | Licence |
| --- | --- | --- | --- |
| `csvq` | [mithrandie/csvq](https://github.com/mithrandie/csvq), SQL for CSV files | Go | MIT |
| `regexp-tree` | [DmitrySoshnikov/regexp-tree](https://github.com/DmitrySoshnikov/regexp-tree), a processor for regular expressions | JavaScript | MIT |

`octodns` in our runs was [octodns/octodns](https://github.com/octodns/octodns), DNS as code in Python.

The paper does not list its codebases. These three occur in [the tasks that Xiaomi released](https://huggingface.co/datasets/XiaomiMiMo/MiMo-V2.6-RL-oss). We chose the commits.

To add one, write another `source.json`. Every check builds the project again, so it should build and pass its tests offline within a few minutes on two CPUs. [`base/Dockerfile`](base/Dockerfile) has Go, Node.js, Python and C++. Add there what else a project needs. A finished task contains the code of its project, so the project's licence holds for it. `task.toml` names it.
