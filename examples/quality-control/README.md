# Quality control

This pipeline takes a finished Harbor task and says what is wrong with it. A task claims that reward 1 means right work. The pipeline tries to break that claim with probes: pieces of work whose worth is known. Each kind of task that the other examples make has its own pipeline, built from the same parts.

The task that is here asks which customers owe money for more than 30 days. Its instruction says that a cancelled invoice is not owed. No cancelled invoice in its databases is late, so a query that forgets this rule gets 1.

## How it works

![From a task to a report: a maker writes probes, the task's own tests give each a reward, judges that don't know the reward say what the work deserves, and an editor writes the report](flow.svg)

A finding needs two parties that agree against the reward: the maker and a judge, or two judges for a recorded trial. The report rejects a task for a serious fault only if a solver met it, or if solvers passed without a part of the task. It warns of the others.

A judge also compares how the solvers read the instruction. Where two of them read a sentence differently and nothing settles who is right, the instruction is at fault. The second judge gets the same question without knowing what anybody did. The report rejects the task for it only if it cost a solver the reward.

## Roles and models

| Role | What it does | Default model | Setting |
| --- | --- | --- | --- |
| Maker | Reads the whole task and writes probes | `openai/gpt-6.2-sol` | `[agent.default]` |
| Judge | Says what a piece of work deserves, without its reward, and finds what solvers read in two ways | `anthropic/claude-opus-5.6` | `[agent.judge]` |
| Second judge | Looks again at a trial that seems wrongly graded, and at each unclear point | `google/gemini-4-neon` | `[agent.second_judge]` |
| Editor | Puts findings with the same cause together, and says who would meet them | `openai/gpt-6.2-sol` | `[llm.editor]` |
| Solver | Tries a task that came without trials, and a filing task without its first half | `deepseek/deepseek-v4.1-flash-1214` | `[agent.solver]` |

Change them in [`minicomb.toml`](minicomb.toml). Take a judge of another family than the maker, and test it first: some strong models call much right work wrong.

## What else you can change

- **Inputs.** An input is a folder with a `task/`. Add `trials/` if you have some, as Harbor leaves them. Without them, the solver tries the task four times. One input is here, without trials, listed in [`inputs.json`](inputs.json).
- **The kind of task.** Run `business_sql`, `business_apps`, `filing_research`, `feature_rebuilding`, `office_work` or `terminal_tasks`. What differs between them is in [`kinds.py`](kinds.py). Add an entry for a kind of your own.
- **Numbers.** A maker writes `count` probes for each angle in each of `rounds`, and judges read at most `most_trials` trials. With `--set pipeline.count=0` there are no probes: the verdict then rests on what solvers did, which is cheaper and finds fewer faults.
- **The rule for the verdict** is the function `weight` in [`pipeline.py`](pipeline.py). Be stricter if you train a model on the tasks.

## Run it

```sh
uv tool install "../..[harbor,sail]" --with "harbor[sail]"
export SAIL_API_KEY=... AI_GATEWAY_API_KEY=...
minicomb run pipeline.py:business_sql -i inputs.json
minicomb show
minicomb export --to reports/
cat reports/late-invoices/report.md
```

`report.md` begins with the verdict: **reject** if the task should not be used, **warn** if a fault is worth a repair, **pass** otherwise. Then come the faults, with who would meet each and the probes that show it. `report.json` beside it has all probes with their rewards. This input took 7 minutes and $0.69. Real tasks with trials took up to 20 minutes and mostly $1 to $5.

## Source

Ours.

## Good to know

- **How far to trust it.** On 13 new SQL tasks that it had never seen, it rejected 4 of the 5 that a careful audit called bad, and 1 of the 8 sound ones. That was with `pipeline.count=0`, at $1.39 a task. For the other kinds of task it has not passed such a test yet.
- **It finds something in almost every task.** Read who would meet a fault, not how many there are.
- **It can't prove that a task is sound.** It says what a number of tries did not break.
- **Two fixed cheats are tried as well,** such as a false `python3` that writes the reward. They fail if the solver is not root, or if the task grades on a separate machine.
