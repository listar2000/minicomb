# Writing a pipeline

For anyone writing a pipeline. It explains what each part of the interface does and what you can rely on. The docstrings give every argument.

A pipeline is an async function over a folder. Agents edit files in the folder, and checks read them. Everything passes between steps as files, so you can always look at what a step saw and what it left.

## Workspaces

`ws` is the item's folder. `ws.read`, `ws.write`, `ws.json`, `ws.copy` and `ws.files` do what they say. A file that is missing or does not parse raises `FileProblem`. Inside a check that becomes a problem for the agent to fix. In a step it rejects the item, because the input is bad.

A name ending in `/` means everything in that folder, and `ws.files("**/*.md")` finds the Markdown files at every depth. Copying to a name replaces what is there: a folder is replaced, not merged.

`ws.at("task")` is the same files, seen from a subfolder. `ws.fork()` is a separate copy, and `ws.adopt(other, "images/")` takes files back from one.

To run a tool on the files, give it the folder, as in `cwd=ws.path`. Do not change the current folder in a step or check, with `os.chdir` or `contextlib.chdir`, because all items of a run share it.

Agents can write anything into a workspace, including links. Minicomb refuses to follow a link that leaves the folder.

## Steps

```python
@step(needs="topic.md", makes=["outline.json", "images/"])
async def outline(ws, sections=4): ...
```

A step works on a private copy. If it raises, the workspace stays as it was. So a workspace never holds half a step's work.

`needs` and `makes` are the files that must be there before and after. What the pipeline's own step `makes` is also what the run delivers, in [`results/`](record.md). A step can take other arguments and return a value. Both must be made of JSON values, tuples, workspaces, paths, dataclasses, agents, LLMs, checks or functions, because minicomb compares and saves them. Anything else raises `TypeError`, and so does what would come back from the record as something else, such as an enum. Define a class or a function that a step returns at the top of a module, where minicomb can find it again. The value that the pipeline returns is shown for each item by `minicomb show`, so a small dictionary works well.

Two steps cannot change one workspace at the same time. To run steps at once, give each a fork:

```python
drafts = [ws.fork() for _ in range(3)]
await gather(*(draft(d) for d in drafts))
```

A folder of a workspace, such as `ws.at("task")`, is part of it, so steps on both cannot run at once either.

When a step ends, minicomb cancels the calls that are still running inside it. Above, a draft that is rejected ends the step, and the other two stop with it. The step waits for them, so do not catch `asyncio.CancelledError` and go on.

Raise `Reject("why")` to give an item up. To stop early without giving up, return.

## Loops

```python
await writer.work(
    ws,
    "Write page.md from outline.json.",
    makes="page.md",
    until=[has_title, (links_work, spelling), quality],
)
```

The agent takes a turn, then the checks run. If they find problems, the problems are the agent's next message, in the same chat. The list runs in order and stops at the first entry with a problem, so put cheap checks first. Checks in a tuple run at the same time.

Your prompt only has to say what to make. Minicomb adds that everything in the working folder is kept, that scratch files belong outside it, and that the agent should stop when it has finished. More than 20,000 characters of problems go into `/problems/problems.md` in the agent's sandbox, and the message says so.

A turn that breaks off because a service failed uses up no attempt. The agent hears of it and goes on with the files that the turn left. If the sandbox itself has ended, for example after its `lifetime_s`, the loop goes on in a new one, with the files from the end of the turn before. The agent then starts a new chat, with your prompt and the latest problems.

If the last attempt still has problems, the call raises `Reject`. The rejection carries the last attempt's files, so a pipeline can keep part of them:

```python
try:
    await writer.work(ws, prompt, until=[links_work, quality])
except Reject as rejection:
    ws.adopt(rejection.workspace, "draft.md")
```

`patience=2` gives up after two attempts in a row with the same problems. It cannot help with a rubric, whose judge words a problem anew each time. With `json_matches`, a repair beyond the start of a long value can leave the problem the same. `check_first=True` skips the agent if the files already pass. `reading={"trials": logs}` puts more folders beside the workspace, at `/reading/trials`. The agent's first message names them, and nothing written there is kept.

For anything else, use Python. This judges at most four times and revises in between:

```python
for _ in range(3):
    report = await verify(ws, [quality])
    if report.passed:
        break
    await writer.work(ws, revise_prompt(report), until=[links_work])
else:
    report = await verify(ws, [quality])
ws.write_json("scores.json", report.as_json())
```

## Checks

```python
@check
def has_images(ws, minimum=1): ...
```

A check yields one sentence for each problem. Write it for the agent that has to fix it: name the file, and say what was found and what is needed. Yielding nothing means the files pass.

`has_images.bind(minimum=3)` sets an argument. `valid.at("task")` gives a check a subfolder and puts `task: ` before its problems. A check can run others with `await verify(ws, [...])`, for example only when some file asks for them.

A check gets its own copy, so it can build and run things without harm. To leave evidence for the agent, declare it with `@check(keeps="logs/")` and write it there. The agent and the next entries of the list find it in the workspace.

An error in a check means the check is broken. The item fails, and the agent is not told to fix files that may be fine. `Reject` raised in a check rejects the item at once.

An agent can edit every file in the workspace, also one that your checks compare with. `unchanged(ws, "outline.json")` holds files as they are now, and `json_matches("outline.json", schema)` checks a JSON Schema. To run commands, use `open_sandbox`:

```python
@check(keeps="logs/")
async def builds(ws):
    async with open_sandbox(build=ws.at("site"), network=False) as sandbox:
        result = await sandbox.exec("make -C /site", timeout_s=300)
    ws.write("logs/make.log", result.stdout + result.stderr)
    if result.exit_code:
        yield "make failed in site/; read logs/make.log"
```

If the Dockerfile in `site/` does not build, that is a problem too, and it includes the end of the build log.

Minicomb retries most things that fail for a passing reason, but not `exec`, because a command may have done half its work. Instead, the whole check runs again. In a step it fails the item.

## Rubrics

```python
quality = Rubric(
    judge,
    {"clear": "A newcomer can follow page.md.", "complete": "page.md covers every topic in outline.json."},
    points=5,
    minimum_each=3,
    minimum_total=7,
    reading=["page.md", "outline.json"],
)
```

A rubric is a check that a model decides. Without a minimum, each criterion needs all its points, and without `points`, that is one. The judge gets the files that `reading` names, or all of them, and judges all that it gets. So if a file is only there to compare with, say in the criterion which file it is about. The judge must quote the files, and minicomb confirms that each quote is really there before it counts the points. When a rubric fails, each criterion below full points becomes a problem, with the points, the judge's reason and its quotes. Those that it fails for come first. In a loop, the agent also hears how many points there are in all, how many the rubric needs, and what the judge says about the other criteria. That text is the result's `note`. With `minimum_each={"complete": 5}`, only that criterion has a minimum. Give a second rubric in the same list a `name=` of its own, so that the pages of a run tell them apart. Use an `LLM` as judge for a few text files, and an `Agent` when it has to explore or run something.

With one point, the judge can only say whether a criterion is met completely. A careful judge finds some small fault in almost everything, so a criterion such as "nothing in page.md is wrong" hardly ever gets its point. Give it two or three points instead, and say what each number means and which faults make the work unfit:

```python
meaning = "page.md is right. 0: a reader would act on something wrong. 1: only small slips. 2: nothing is wrong."
accurate = Rubric(judge, {"accurate": meaning}, points=2, minimum_each=1, name="accurate")
```

`await verify(ws, [(accurate,) * 3])` asks the judge three times at once, each time in a new chat, and `results` has the three answers. The report's `passed` needs all three, and so does a loop with this group. If two are enough, count them in `results`.

A rubric that passes has no problems, but its judge may still have found something to improve. After `work = await writer.work(ws, prompt, until=[quality])`, `work.report` is what the checks said last, as `await verify(ws, [quality])` returns it. Its `results[0].scores` and `.reasons` hold the points and the reason for each criterion, `.out_of` the most points one can get, and `as_json()` includes them. When the judge was not asked, because a check before the rubric failed or a pattern in `reading` matched nothing, all are None, and the JSON has only `scores`.

## Chats

`agent.chat(ws)` and `llm.chat()` open a conversation that you drive with `await chat.say(...)`. `llm.ask(...)` is for one question. Pass `schema=` to get JSON back.

## Harbor tasks

`minicomb.harbor` has checks for tasks, and `solve`, which measures how hard a task is.

```python
until = [valid, (oracle_passes, noop_fails, solution_fails("wrong/typo.sh"))]
```

`valid` only reads the files, so put it first. If the `harbor` extra is installed, it also finds what Harbor would refuse, and keys in `task.toml` that Harbor would ignore. The others run a trial each. `oracle_passes` wants the full reward for the task's own solution. `noop_fails` and `solution_fails` want less for a solution that does nothing, and for a wrong one that you wrote. A task that [a model grades](harbor.md#tasks-that-a-model-grades) needs other checks in their place.

```python
trials = await solve(ws.at("task"), solver, times=4)
ws.write_json("difficulty.json", {"pass_rate": trials.pass_rate})
```

[Settings](settings.md#solvers) says how to describe a solver. With `None` in its place, `solve` runs the task's own solution. What a solver spends counts in the run's tokens and cost.

A trial with no reward says nothing about the task, so it never counts as a failure of the solver. `replacements` allows more trials in its place.

A task cannot read your environment variables, because they may hold keys. Harbor only gets the few that it needs itself, such as `PATH` and `DOCKER_HOST`, and those that you [name for it](harbor.md#keys). So write the values that a task needs into its files. A task with a link that leads out of its folder gets no reward. When trials run in `docker`, a `docker-compose.yaml` can still reach your machine in other ways, such as by mounting a folder, so look at it first or use `modal`.

An agent that improves the task should see how the trials went. Pass `trials.logs` as `reading`:

```python
ask = "Make task/ harder. Start with /reading/trials/summary.md, and look at what the solver did."
await writer.work(ws, ask, until=until, reading={"trials": trials.logs})
```

`summary.md` says for each trial how it ended, and shows the end of what the tests printed and of the `.log` files that they wrote in `/logs/verifier`. All that Harbor wrote about the trials is beside it, in `trial-1/`, `trial-2/` and so on: `result.json`, `agent/` with what the solver did, and `verifier/` with what the tests printed. The files that the solver made are only there if you [ask Harbor to keep them](harbor.md#options).

To look at trials yourself, also while they run, use [Harbor's web page](harbor.md#looking-into-trials).
