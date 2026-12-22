# Writing a pipeline

For anyone writing a pipeline. It explains what each part of the interface does and what you can rely on. The docstrings give every argument.

A pipeline is an async function over a folder. Agents edit files in the folder, and checks read them. Everything passes between steps as files, so you can always look at what a step saw and what it left.

## Workspaces

`ws` is the item's folder. `ws.read`, `ws.write`, `ws.json`, `ws.copy` and `ws.files` do what they say. A file that is missing or does not parse raises `FileProblem`. Inside a check that becomes a problem for the agent to fix. In a step it rejects the item, because the input is bad.

A name ending in `/` means everything in that folder, and `ws.files("**/*.md")` finds the Markdown files at every depth. Copying to a name replaces what is there: a folder is replaced, not merged.

`ws.at("task")` is the same files, seen from a subfolder. `ws.fork()` is a separate copy, and `ws.adopt(other, "notes/")` takes files back from one.

Agents can write anything into a workspace, including links. Minicomb refuses to follow a link that leaves the folder.

## Steps

```python
@step(needs="input.json", makes=["report.json", "data/"])
async def research(ws, depth=2): ...
```

A step works on a private copy. If it raises, the workspace stays as it was. So a workspace never holds half a step's work.

`needs` and `makes` are the files that must be there before and after. A step can take other arguments and return a value. Both must be made of JSON values, workspaces, paths, dataclasses, agents, LLMs or checks, because minicomb compares and saves them. Anything else raises `TypeError`. The value that the pipeline returns is shown for each item by `minicomb show`, so a small dictionary works well.

Two steps cannot change one workspace at the same time. To run steps at once, give each a fork:

```python
drafts = [ws.fork() for _ in range(3)]
await gather(*(draft(d) for d in drafts))
```

A folder of a workspace, such as `ws.at("task")`, is part of it, so steps on both cannot run at once either.

When a step ends, minicomb cancels the calls that are still running inside it. Above, a draft that is rejected ends the step, and the other two stop with it.

Raise `Reject("why")` to give an item up. To stop early without giving up, return.

## Loops

```python
await writer.work(
    ws,
    "Write a Harbor task from idea.md.",
    makes=["task.toml", "tests/"],
    until=[valid, (oracle_passes, noop_fails), fair],
)
```

The agent takes a turn, then the checks run. If they find problems, the problems are the agent's next message, in the same chat. The list runs in order and stops at the first entry with a problem, so put cheap checks first. Checks in a tuple run at the same time.

If the last attempt still has problems, the call raises `Reject`. The rejection carries the last attempt's files, so a pipeline can keep part of them:

```python
try:
    await reviewer.work(ws, prompt, until=[verdict_ok, sound])
except Reject as rejection:
    ws.adopt(rejection.workspace, "notes/")
```

`patience=2` gives up after two attempts in a row with the same problems. It cannot help with a rubric, whose judge words a problem anew each time. `check_first=True` skips the agent if the files already pass. `reading={"trials": logs}` puts more folders beside the workspace, at `/reading/trials`, and nothing written there is kept.

For anything else, use Python. This judges at most three times and revises in between:

```python
for _ in range(2):
    report = await verify(ws, [quality])
    if report.passed:
        break
    await writer.work(ws, revise_prompt(report), until=SOUND)
else:
    report = await verify(ws, [quality])
ws.write_json("review.json", report.as_json())
```

## Checks

```python
@check
def cites_sources(ws, minimum=1): ...
```

A check yields one sentence for each problem. Write it for the agent that has to fix it: name the file, and say what was found and what is needed. Yielding nothing means the files pass.

`cites_sources.bind(minimum=3)` sets an argument. `valid.at("task")` gives a check a subfolder and puts `task: ` before its problems. A check can run others with `await verify(ws, [...])`, for example only when some file asks for them.

A check gets its own copy, so it can build and run things without harm. To leave evidence for the agent, declare it with `@check(keeps="logs/")` and write it there. The agent and the next entries of the list find it in the workspace.

An error in a check means the check is broken. The item fails, and the agent is not told to fix files that may be fine. `Reject` raised in a check rejects the item at once.

`unchanged(ws, "seed.json")` holds files as they are now, and `json_matches("report.json", schema)` checks a JSON Schema. To run commands, use `open_sandbox`:

```python
@check(keeps="logs/")
async def builds(ws):
    async with open_sandbox(build=ws.at("recipe"), network=False) as sandbox:
        result = await sandbox.exec("bash /recipe/build.sh", timeout_s=600)
    ws.write("logs/build.log", result.stdout + result.stderr)
    if result.exit_code:
        yield "recipe/build.sh failed; read logs/build.log"
```

If the Dockerfile in `recipe/` does not build, that is a problem too, and it includes the end of the build log.

Minicomb retries most things that fail for a passing reason, but not `exec`, because a command may have done half its work. Instead, the whole check runs again. In a step it fails the item.

## Rubrics

```python
quality = Rubric(
    judge,
    {"depth": "Each claim names a mechanism.", "honest": "Nothing goes beyond the sources."},
    points=3,
    minimum_each=2,
    minimum_total=5,
    reading=["report.json", "data/"],
)
```

A rubric is a check that a model decides. The judge must quote the files, and minicomb confirms that each quote is really there before it counts the points. Use an `LLM` as judge for a few text files, and an `Agent` when it has to explore or run something.

## Chats

`agent.chat(ws)` and `llm.chat()` open a conversation that you drive with `await chat.say(...)`. `llm.ask(...)` is for one question. Pass `schema=` to get JSON back.

## Harbor tasks

`minicomb.harbor` has checks for tasks (`valid`, `oracle_passes`, `noop_fails`, `solution_fails`), and `solve`, which measures how hard a task is:

```python
trials = await solve(ws.at("task"), solver, times=5)
if trials.pass_rate <= 0.4:
    return
```

[Settings](settings.md#solvers) says how to describe a solver. With `None` in its place, `solve` runs the task's own solution.

A trial with no reward says nothing about the task, so it never counts as a failure of the solver. `replacements` allows more trials in its place.

`trials.logs` holds what Harbor wrote about each trial, in `trial-1/`, `trial-2/` and so on: `result.json`, `agent/` with what the solver did, and `verifier/` with what the tests printed. Pass it as `reading` to an agent that should judge them.
