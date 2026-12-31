# Components

<!-- scripts/api_pages.py makes this page from the docstrings in src/minicomb. Change them, not the page. -->

[All names](README.md) has the list of this and the other pages.

## CAUSES

```python
from minicomb.components.harbor import CAUSES
```

What the default causes `work` and `task` mean in [`explain_failures`](components.md#explain_failures).

It is a `Mapping[str, str]`.

## explain_failures

```python
from minicomb.components.harbor import explain_failures

await explain_failures(
    ws: Workspace,
    trials: Trials,
    judge: Agent,
    *,
    question: str = QUESTION,
    causes: Mapping[str, str] = CAUSES,
    task: str = "task",
) -> dict[str, dict[str, str]]
```

Ask `judge` to explain the failed trials from [`solve`](harbor.md#solve). Skip trials that got no reward.

The judge sees only the task in `task` and the failed trials' folders in `trials.logs`. Use `task="."` if the workspace is the task. The judge works on a fork of `ws`. After `question` it gets the names and meanings in `causes`, the trials and how to answer.

Return a `cause` and a `why` for each trial by folder name. A `why` can give the solution away. It is for the author, never for a solver. With no failures, return `{}` without starting the judge. Raise [`Reject`](pipelines.md#class-reject) if the judge's last attempt still has problems.

## hard_but_fair

```python
from minicomb.components.harbor import hard_but_fair

hard_but_fair(now: Round) -> bool
```

Some valid trials passed and some failed. The judge explained every failure and blamed none on the task.

Only the cause `task` counts as a fault of the task. If your judge has `causes` of its own, keep that name for every such fault, or give [`harden`](components.md#harden) your own `until` and `remind`. Otherwise it accepts a task that the judge found unfair.

## harden

```python
from minicomb.components.harbor import harden

await harden(
    ws: Workspace,
    solver: Agent | Callable[[Workspace], Awaitable[Trials]],
    revise: Callable[[Workspace, str, Round], Awaitable[object]] | None,
    *,
    judge: Agent | Callable[[Workspace, Round], Awaitable[dict[str, dict[str, str]]]] | None = None,
    until: Callable[[Round], bool] = hard_but_fair,
    remind: Callable[[Round], str] = what_was_wrong,
    otherwise: Callable[[Round], Round] | None = None,
    times: int = 4,
    rounds: int = 3,
    task: str = "task",
) -> Round
```

Try a task and revise it until `until(now)` holds. Return that round and copy only its `task` folder into `ws`.

All rounds share one fork of `ws`. For an agent, `times` sets the number of trials and allows as many replacements. A function `solver(fork)` chooses that number itself and must leave the task it tried in place. If it returns no valid trials, raise [`MinicombError`](pipelines.md#class-minicomberror).

With an agent as `judge`, `harden` calls [`explain_failures`](components.md#explain_failures). A function `judge(fork, now)` runs even when all trials passed and may revise the task itself. In that case pass None for `revise`. Otherwise, between rounds, `revise(fork, remind(now), now)` prepares the next task. Without a judge, give your own `until`.

Raise `ValueError` before the first trial if `rounds` is less than 1, or if an agent as solver has `times` below 1, or below 2 with [`hard_but_fair`](components.md#hard_but_fair). The same goes for [`hard_but_fair`](components.md#hard_but_fair) without a judge, and for more than one round when `revise` is None and `judge` is not a function.

`until(now)` must return a bool or the call raises `TypeError`. Call `otherwise(now)` only if `until` returns False on the last round. It chooses that round or an earlier one. Without it, raise [`Reject`](pipelines.md#class-reject) with the last reminder and the version that was tried. If anything raises, `ws` stays as it was.

## name_task

```python
from minicomb.components import name_task

await name_task(ws: Workspace, title: str, *, task: str = "task") -> str
```

Return a folder name for the finished task in `task`.

Start with `"task"` and the words of the lowercased title (ASCII letters and digits), joined by hyphens. Keep the first 50 characters and drop any trailing hyphen. To tell tasks with the same title apart, append a hyphen and the first eight hex digits of a hash of the file names and contents in `task`. Raise [`FileProblem`](pipelines.md#class-fileproblem) if the folder is missing or empty.

## pack

```python
from minicomb.components import pack

await pack(
    ws: Workspace,
    template: Path,
    task: str,
    *,
    fill: Mapping[str, object] | None = None,
    files: Mapping[str, str | Path] | None = None,
) -> None
```

Replace `task` in the workspace with the folder `template` on this computer.

Fill `$name` from `fill` in the template's `instruction.md` and `task.toml`. Either file may be absent. In `task.toml`, put each placeholder inside double quotes, as in `name = "tasks/$name"`. Write `$${API_KEY}` to leave `${API_KEY}` for Harbor. Passing a key in `fill` writes it into the task. A stray `$`, a missing value, a value used in neither file or invalid TOML raises `ValueError`.

Each key of `files` names a place in the task. Copy its file or folder unchanged from the workspace (a string) or this computer (a `Path`), without filling in placeholders. A missing source raises [`FileProblem`](pipelines.md#class-fileproblem).

Give the task a subfolder of its own. If `task` is the workspace itself or overlaps a source in the workspace, raise `ValueError` before changing anything. Links are not followed for this, so give no source that leads into `task` through a link: it is gone when it would be copied.

## prompts

```python
from minicomb.components import prompts

prompts(folder: Path) -> Callable[..., str]
```

Return a prompt reader that a step can take as an argument.

With `prompt = prompts(folder)`, `prompt("requests", count=10)` reads `folder/requests.md` and fills in `$count`. Pass a mapping as the second argument to share values across prompts, using keywords to override them. As in `string.Template`, write `$$` for a dollar sign. Braces in JSON and dollars in the values stay as they are. A missing file raises `FileNotFoundError`. A stray `$`, a missing value or an unused keyword raises `ValueError`.

When a step takes the reader as an argument, only the folder's path counts when the run resumes. Pass the filled text to the step if editing the prompt should make the step run again.

## proven

```python
from minicomb.components.harbor import proven

proven(task: str = ".", *, wrong: str | Sequence[str] = ()) -> list[Check | tuple[Check, ...]]
```

Return checks for the task in `task`. After [`valid`](harbor.md#valid) passes, the solution trials run at the same time.

The task's solution has to pass. Doing nothing and each solution in `wrong` have to fail. Give one name or several, each a script or a solution folder relative to the workspace. Missing files raise no error here. The checks report problems when you pass the list to [`verify`](pipelines.md#verify) or `until`.

## QUESTION

```python
from minicomb.components.harbor import QUESTION
```

What [`explain_failures`](components.md#explain_failures) asks if you give it no `question`.

It is a `str`.

## class Round

```python
from minicomb.components.harbor import Round
```

One round of [`harden`](components.md#harden), numbered from 1 to `of`. Follow `before` to see the earlier rounds.

A step that takes a round runs again on resuming if you change `rounds`, because `of` is another then.

- `round.number: int`
- `round.of: int`
- `round.task: Version`: The whole workspace as the solver tried it, before the judge could change it.
- `round.before: Round | None`
- `round.trials: Trials`
- `round.why: dict[str, dict[str, str]] | None`: The judge's answer as in [`explain_failures`](components.md#explain_failures). Empty if nothing failed, None without a judge or while it works.

### round.is_last

```python
round.is_last: bool
```

Whether no other round follows, whatever `until` says.

## what_was_wrong

```python
from minicomb.components.harbor import what_was_wrong

what_was_wrong(now: Round) -> str
```

Tell the author what to repair, or how to change the difficulty if the task needs no repair.

As in [`hard_but_fair`](components.md#hard_but_fair), only failures with the cause `task` are faults to repair. Without any, a mixed result counts as too easy, so a rule with a lower limit needs a `remind` of its own.
