# Harbor tasks

<!-- scripts/api_pages.py makes this page from the docstrings in src/minicomb. Change them, not the page. -->

[All names](README.md) has the list of this and the other pages.

## solve

```python
from minicomb.harbor import solve

await solve(
    files: Workspace | Version | Path,
    solver: Agent | None,
    *,
    times: int,
    replacements: int = 0,
    allow_fewer: bool = False,
) -> Trials
```

Have a solver try a Harbor task, and get its [`Trials`](harbor.md#class-trials). A trial without a reward is invalid, and does not count. With the defaults, one is enough to raise an error.

```python
trials = await solve(ws.at("task"), Agent("solver"), times=4)
if trials.passes == 4:
    ask = "Make task/ harder. Start with /reading/trials/summary.md."
    await author.work(ws, ask, writes="task/", reading={"trials": trials.logs})
```

[docs/write/harbor.md](../write/harbor.md) says what a task can reach, and [docs/run/settings.md](../run/settings.md) what a solver's settings mean.

Have `solver` try the task `times` times, each in a new sandbox. None runs the task's own solution instead.

A solver never gets `solution/` or `tests/`.

Up to `replacements` more trials replace invalid ones. If there are still fewer than `times` valid trials, raise [`MinicombError`](pipelines.md#class-minicomberror), or return what there is with `allow_fewer`.

## noop_fails

```python
from minicomb.harbor import noop_fails
```

A solution that does nothing earns less than the full reward, and the tests do grade it.

It is a `Check`.

## oracle_passes

```python
from minicomb.harbor import oracle_passes
```

The task's own solution earns the full reward.

It is a `Check`.

## solution_fails

```python
from minicomb.harbor import solution_fails

solution_fails(name: str, *, task: str = ".") -> Check
```

As [`noop_fails`](harbor.md#noop_fails), for a wrong solution you wrote. `name` is a file to use as `solve.sh`, or a folder to use as `solution/`, and `task` is the task's folder. Both are relative to the workspace.

## class Trial

```python
from minicomb.harbor import Trial
```

One graded try at a Harbor task. It is valid when it has a reward, and `error` says why it has none.

- `trial.reward: float | None`
- `trial.folder: Path`: Its folder in `Trials.logs`: `result.json`, `agent/` with what the solver did, `verifier/` with what the tests printed, and `artifacts/`. If the task has steps, each has its own three folders in `steps/<name>/`.
- `trial.error: str | None`
- `trial.usage: Usage | None`: What the solver spent, as Harbor says it. With None, or a `cost_usd` of None, Harbor did not say it. If Harbor repeated trials of a call, the first with a cost also has what the deleted ones cost.
- `trial.judged: tuple[tuple[str, Usage], ...]`: What the judges of Harbor's rewardkit spent in the tests, each with the ID of its model.

### trial.valid

```python
trial.valid: bool
```

Whether it has a reward. A trial without one says nothing about the task.

### trial.passed

```python
trial.passed: bool
```

Whether it got the full reward, which is at least 1.

## class Trials

```python
from minicomb.harbor import Trials
```

A solver's trials at one task.

- `trials.trials: Sequence[Trial]`
- `trials.logs: Version`: `summary.md`, which says how each trial ended, and each trial's `folder`, named `trial-1`, `trial-2` and so on. Pass it as `reading`.

### trials.valid

```python
trials.valid: int
```

How many trials have a reward.

### trials.passes

```python
trials.passes: int
```

How many trials got the full reward.

### trials.pass_rate

```python
trials.pass_rate: float
```

The share of valid trials that passed. It raises `ZeroDivisionError` when none was valid.

## valid

```python
from minicomb.harbor import valid
```

The files of a task are there, no link leads out of it, and `task.toml` parses. With the `harbor` extra, Harbor also has to accept the task and know every key in `task.toml`.

It is a `Check`.
