# Writing a pipeline

For anyone writing a pipeline. This page has the calls and their rules, and the docstrings give every argument. [Under the hood](under-the-hood.md) says in less than ten minutes what happens while a pipeline runs, and which way of writing one makes good use of it.

A pipeline is an async function over a folder. Agents edit files in the folder, and checks read them. You say which agent does what, what it `sees` and what it `writes`. Minicomb takes care of the rest.

In this one, an agent writes a question about a text, and two others answer it at the same time. Neither finds the other's answer. If they agree, the question is clear:

```python
from asyncio import gather

from minicomb import Agent, check, step, verify

author, reader = Agent("author"), Agent("reader")


@check
def answers_agree(ws):
    one, two = ws.read("answers/1.txt"), ws.read("answers/2.txt")
    if one.strip() != two.strip():
        yield f"question.md is not clear: one reader answered {one!r}, and the other {two!r}"


def answer(ws, number):
    ask = f"Answer question.md from text.md. Write only the number, in answers/{number}.txt."
    return reader.work(ws, ask, sees=["text.md", "question.md"], writes=f"answers/{number}.txt")


@step(writes=["question.md", "answers/"])
async def quiz(ws):
    ask = "Write a question about text.md whose answer is a number, in question.md."
    await author.work(ws, ask, writes="question.md")
    await gather(answer(ws, 1), answer(ws, 2))
    (await verify(ws, [answers_agree])).require()
```

## Workspaces

`ws` is the item's folder. `read`, `write`, `json`, `files`, `exists`, `copy` and `remove` do what they say. The files may be on another machine, so you await each call, as in `await ws.read("notes.md")`. Only `ws.at`, `ws.fork` and `ws.version` need no `await`.

A file that is missing or does not parse raises `FileProblem`. Inside a check that becomes a problem for the agent to fix. In a step it rejects the item, because the input is bad.

A name stands for a file, or for a folder with everything in it. In a pattern, `*` stays within one part of the path, `**` crosses parts, and `!` leaves something out. So `ws.files("**/*.md", "!notes/")` finds the Markdown files at every depth, except in `notes/`. With a slash at its end, a pattern with `*` takes only folders and what is in them: `*/` finds `notes/a.md`, but not a loose `a.md` or a link beside the folders.

`ws.at("task")` is the same files, seen from a subfolder. For an agent, that folder is then all of `/workspace`.

Python code that needs real files gets a copy of them on your computer, which is there until the step ends. Never call `os.chdir`, because all items of a run share the current folder:

```python
folder = await ws.fetch("data/")
draw_chart(folder / "data/prices.csv", folder / "chart.svg")
await ws.copy(folder / "chart.svg", "images/chart.svg")
```

For `copy`, a string names something in the workspace or in a version, and a `Path` something on your computer. A `Path` means the same for `reading`, services and `open_sandbox`, which also take a workspace or a version. Here, `HERE = Path(__file__).parent` is the folder of your pipeline. Without it, `"template"` would be a name in the workspace:

| Call | Where the files come from | What moves |
| --- | --- | --- |
| `ws.copy("draft.md", "old.md")` | This workspace | Nothing, however large they are |
| `ws.copy("task", of=before)` | [A version or a fork](#versions-and-forks) | Nothing |
| `ws.copy(HERE / "template", "task")` | Your computer | They are read at each call, and go to the item's machine with the next agent or command |
| `ws.copy("trial-1", of=trials.logs)` | Your computer, because [a service](#services) made them | The same |
| `ws.fetch("data/")` | This workspace | What is not on your computer yet comes there |

With Docker, all of this is on your computer.

## What a call sees and writes

- **`sees`** is what is there. An agent finds no trace of any other file, not even its name, so hide what would give an answer away. It also sees what it may write, so an agent with `sees` needs `writes` too, and what its checks may write as evidence.
- **`writes`** is what is kept. If an agent changes or removes another file, minicomb puts it back. If it adds one elsewhere, the workspace never gets it. The agent hears of both, so you need no check for it. For a folder with Python code, write `writes=["app/", "!**/__pycache__/"]`.

Without `sees`, everything is there. Without `writes`, everything that an agent does is kept, and nothing that a check, a judge or a command does.

A plain name in `sees` has to exist when an agent starts, and one in `writes` when an agent or a step has finished. A pattern with `*` may match nothing, so write `notes/**` for a folder that may stay empty. Only a [rubric](#rubrics) needs a file for each entry of its `sees`.

## Steps

What a step `writes` reaches the workspace when it returns, all of it at once. If it raises, nothing does. With `writes=()`, it keeps no files, which suits a step that only judges.

Other files that the step or its agents make are scratch, and end with it. Your own code may not change a file outside `writes` that was there before. Without `writes`, all files reach the workspace. What the pipeline's own step `writes` is the item's [output](record.md).

A step can take more arguments than the workspace, and return a value. Both must be made of JSON values, tuples, [versions](#versions-and-forks), paths, dataclasses, agents, LLMs, checks or functions, because minicomb compares and saves them. Define a class or a function that a step returns at the top of a module, where minicomb can find it again. `minicomb show` shows what the pipeline returned.

A review whose criteria you still change should be a step of its own. In the author's `until`, new criteria would make all of its work [again](record.md#resuming). So put the review behind the loop, and give the author what it finds:

```python
@step(writes=())
async def review(ws):
    return (await verify(ws, [quality])).problems


ask = "Write page.md."
for _ in range(3):
    await writer.work(ws, ask, writes="page.md", until=[has_title])
    if not (problems := await review(ws)):
        break
    ask = "\n\n".join(["Repair this in page.md:", *problems])
else:
    raise Reject("the review still finds problems", problems=problems)
```

When a step ends, minicomb cancels the calls that are still running inside it, so do not catch `asyncio.CancelledError` and go on. Raise `Reject("why")` to give an item up.

## Loops

```python
await writer.work(
    ws,
    "Write page.md from outline.json.",
    writes="page.md",
    until=[has_title, (links_work, spelling), quality],
)
```

The agent works until it stops, then the checks run. That is an attempt. If they find problems, the problems are the agent's next message, in the same session. The list runs in order and stops at the first entry with a problem, so put cheap checks first. Checks in a tuple run at the same time. Your prompt only has to say what to make, because minicomb adds which files are kept.

If the last attempt still has problems, the call raises `Reject`, and the workspace stays as it was. The rejection has the agent's last version, so a pipeline can keep part of it:

```python
try:
    await writer.work(ws, prompt, writes=["draft.md", "notes/"], until=[links_work, quality])
except Reject as rejection:
    await ws.copy("notes", of=rejection.version)
```

`check_first=True` skips the agent if the files already pass. `patience=2` gives up after two attempts in a row with the same problems. `reading={"corpus": Path("corpus")}` puts a folder of your computer beside the workspace, at `/reading/corpus`, and tells the agent.

## Working at the same time

Calls can work on one workspace at the same time if each `writes` something else, as the two readers above do. All start from the same files, and none sees what another does meanwhile.

Minicomb merges nothing. If two calls could write the same file, also as the evidence of their checks, the second raises `WorkspaceBusy` before it starts. So divide the work by files, and afterwards check what depends on several parts.

If each part takes several calls, give each a [fork](#versions-and-forks), which sees nothing of the others, and copy what it made:

```python
async def translate(ws, language):
    part, name = ws.fork(), f"out/{language}.md"
    await writer.work(part, f"Translate text.md to {language}, in {name}.", writes=name)
    await editor.work(part, f"Make {name} sound natural.", writes=name, until=[natural])
    await ws.copy(name, of=part)


await gather(translate(ws, "German"), translate(ws, "French"))
```

Two calls of one step write the same files, so they need a fork each too, or a subfolder each, as in `build(ws.at("apps/1"))`.

A call that starts while others still work may find other files of theirs when a run goes on, and then it is made again. A fork prevents that, and so does saying what the call and its checks see, as in `@check(sees="answers/")`. With `sees`, a check that asks for another file that is there raises an error.

## Versions and forks

`ws.version` is the folder as it is now. It never changes, and you can read it like a workspace. So you can go back:

```python
before = ws.version
await author.work(ws, "Make task/ harder.", writes="task/", until=checks)
if (await solve(ws.at("task"), solver, times=4)).passes == 0:
    await ws.copy("task", of=before)
```

`ws.fork()` is a workspace of its own that starts with the same files. Nothing in it reaches `ws` unless you copy it. So rivals can try the same task, and the best result wins:

```python
async def rival(fork, way):
    with suppress(Reject):  # Then its fork stays as it was.
        await coder.work(fork, f"Make app/ faster. Change only {way}.", writes="app/", until=[same_output])


forks = [ws.fork(), ws.fork()]
await gather(rival(forks[0], "how it reads"), rival(forks[1], "how it counts"))
seconds = [await measure(fork) for fork in forks]  # One after the other, so that neither slows the other down.
await ws.copy("app", of=forks[seconds.index(min(seconds))])
```

A version has `fork()` too, for example to go on from `rejection.version`. Steps take and return versions, and not workspaces, so give a step `fork.version`.

## Checks

A check yields one sentence for each problem. Write it for the agent that has to fix it: name the file, and say what was found and what is needed. Yielding nothing means the files pass. With `def`, a check needs no `await`, and may compute for a long time. With `async def`, you await each call as in a step.

A check can have more arguments, and `has_images.bind(minimum=3)` sets one. `valid.at("task")` gives a check a subfolder and puts `task: ` before its problems. `json_matches("outline.json", schema)` checks a JSON Schema.

A check works on a copy of its own, so it can build and change things without harm. What its `writes` covers is kept, whether it passes or not. That is its evidence: the agent and the next entries of the list find it in the workspace. A long log belongs there:

```python
@check(writes="logs/")
def builds(ws):
    ran = ws.run("make -C site", timeout_s=300)
    ws.write("logs/make.log", ran.stdout + ran.stderr)
    if ran.exit_code:
        yield "make failed in site/; read logs/make.log"
```

An error in a check means that the check is broken, so the item fails, and the agent hears nothing. `Reject` rejects the item at once.

## Running commands

`await ws.run("python3 make_data.py", writes="data/")` runs a command in the folder, and keeps only what `writes` names. It has the programs of the image in your [settings](settings.md), and nothing that an agent installed or started for itself. If it writes to a new folder, it has to make that itself. When its machine or the connection fails, it runs again from the start, with the files as they were. So what it does outside the sandbox may happen twice.

To prove that something works where nobody has touched anything, open a new sandbox, here from the Dockerfile in `site/`:

```python
async with open_sandbox(build=ws.at("site"), network=False) as sandbox:
    result = await sandbox.exec("make -C /site", timeout_s=300)
```

A Dockerfile that does not build raises `FileProblem` with the end of the log. If the connection breaks during `exec`, a check runs again, and in a step the item fails.

## Rubrics

```python
quality = Rubric(
    judge,
    {"clear": "A newcomer can follow page.md.", "complete": "page.md covers every topic in outline.json."},
    points=5,
    minimum_each=3,
    minimum_total=7,
    sees=["page.md", "outline.json"],
)
```

A rubric is a check that a model decides: an `LLM` for a few text files, or an `Agent` that can explore and run something. Without a minimum, each criterion needs all its points, and without `points`, that is one.

The judge finds only the files that `sees` names, so leave out what it should not know, such as the solution when it has to say whether a task is clear.

The judge must quote the files, and minicomb confirms that each quote is there. When a rubric fails, each criterion below full points becomes a problem, with the judge's reason and its quotes.

A careful judge finds some small fault in almost everything, so with one point, a criterion such as "nothing in page.md is wrong" hardly ever gets it. Give it two or three, and say in the criterion what each number means, as in "1: only small slips. 2: nothing is wrong."

`await verify(ws, [(quality,) * 3])` asks the judge three times at once, each time in a new session. The report passes if all three do. If two are enough, count them in its `results`, which also have the judge's `scores` and `reasons`. After a loop, `work.report` is the last report.

## Sessions

`agent.session(ws)` and `llm.session()` open a session that you drive with `await session.say(...)`. An agent's session takes `sees` and `writes` too, and the workspace has its files after each reply. `llm.ask(...)` is for one question. Pass `schema=` to get JSON back.

A step with a session in it runs again from the top when it was interrupted. With Modal and Sail, an agent then [goes on in its session](record.md#sessions-that-go-on), and does not repeat a reply that a save has, as long as your code sends the same messages. So don't put a time or a random number in them.

## Services

A service does work outside the item's sandboxes, on a copy of one folder, such as `pictures = await render(ws.at("site"), width=800)`. Its result is saved like that of other calls. [Write a service](services.md) says how to make one.

## Harbor tasks

`minicomb.harbor` has checks for tasks, as in `until=[valid, (oracle_passes, noop_fails, solution_fails("wrong/typo.sh"))]`. `valid` only reads the files, so put it first. The others run a trial each. `oracle_passes` wants the full reward for the task's own solution. `noop_fails` and `solution_fails` want less for a solution that does nothing, and for a wrong one that you wrote. A task that [a model grades](harbor.md#tasks-that-a-model-grades) needs other checks.

`trials = await solve(ws.at("task"), solver, times=4)` has a model try the task four times, and `trials.pass_rate` is the share of trials that passed. [Settings](settings.md#solvers) says how to describe a solver. A trial with no reward says nothing about the task and does not count. `replacements` allows more in its place.

A task reads only those of your environment variables that you [name for Harbor](harbor.md#keys). But when trials run in `docker`, a `docker-compose.yaml` can mount a folder of your machine, so look at it first or use `modal`.

An agent that improves the task should see how the trials went. `trials.logs` is a version, which you can pass as `reading`:

```python
ask = "Make task/ harder. Start with /reading/trials/summary.md, and look at what the solver did."
await writer.work(ws, ask, writes="task/", until=checks, reading={"trials": trials.logs})
```

`summary.md` says how each trial ended. Beside it is all that Harbor wrote, and the files that the solver made if you [ask for them](harbor.md#options).

## Prompts, task files and checks

Import what you need from [`minicomb.components`](../src/minicomb/components/), or copy a function into your pipeline and change it. See [Business apps](../examples/business-apps/pipeline.py) for an example.

```python
from minicomb.components import pack, prompts
from minicomb.components.harbor import explain, proven
```

- With `ask = prompts(HERE / "prompts")`, `ask("requests", count=10)` reads `prompts/requests.md` and puts `10` in each `$count`. Write `$$` for a dollar sign. Braces in JSON need no change.
- `await pack(ws, HERE / "template", "task", fill={"name": name}, files={"solution": "draft"})` replaces `task/` with the template, fills `$name` in `instruction.md` and `task.toml`, then copies `draft` to `task/solution` unchanged. Give the task a folder of its own.
- `until=proven("task", wrong="near-miss.sh")` gives you the [Harbor checks](#harbor-tasks). Once `valid` passes, the trials run at the same time. Leave out `wrong` or give several names. Put your own checks beside them, as in `until=[packaged, *proven("task")]`.
- After `solve`, `why = await explain(ws, trials, judge)` asks an agent about each valid trial of `task/` that failed. For example, `why["trial-2"]` might be `{"cause": "task", "why": "test_order requires a sort order the instruction leaves open."}`. The default causes are `work` and `task`. You can give your own `question`, `causes` (names and meanings) or `task` folder. Never show the reasons to a solver. They can give the solution away.

Every placeholder needs a value, and every prompt keyword or `fill` entry needs a placeholder. In `ask("requests", settings, count=10)`, the prompt can ignore entries in the `settings` mapping, and keywords override them.

In `task.toml`, put placeholders inside double quotes. Write `"$${API_KEY}"` in the template to leave `"${API_KEY}"` for [Harbor](harbor.md#keys). Passing the key in `fill` would write it into the task.

### Revising a task

`harden` tries a task with a solver. The default rule, `hard_but_fair`, stops when some valid trials passed, some failed and the judge explained every failure without finding fault with the task.

```python
from minicomb.components.harbor import harden, proven


async def revise(ws, reminder, now):
    await author.work(ws, reminder, writes="task/", until=proven("task"), reading={"trials": now.trials.logs})


end = await harden(ws, solver, revise, judge=judge)
```

With an agent as solver, budget for `times` trials per round, the judge and a revision between rounds. If a step takes `now`, raising `rounds` changes `now.of` and the step runs again.

`end.task` is a version of the whole workspace after the solver and before the judge. Follow `end.before` for earlier rounds. Only the task folder from the chosen round comes back. Notes outside it stay on the fork. For both `explain` and `harden`, use `task="."` if the whole workspace is the task.

| Argument | What you can change |
| --- | --- |
| `solver` | Give an agent or an async function `solver(ws)` that returns `Trials` with at least one valid trial. It can choose a variant and leave it in the task. |
| `judge` | Give an agent for `explain`, or an async function `judge(ws, now)` that returns the same kind of answer. It can also revise the task, even when all trials passed. |
| `revise` | Prepare the next round as above, or pass `None` if the judge revises or there is only one round. |
| `until` | Give a plain function of the current `Round` that returns a bool, such as `lambda now: 1 <= now.trials.passes <= 2`. With your own rule you can leave out the judge or allow more passes when `now.is_last`. |
| `remind` | A rule with a lower limit needs its own `remind(now)` because `what_was_wrong` treats any mixed result as too easy unless the judge blames the task. |
| `otherwise` | If the last round still fails your rule, `harden` raises `Reject` unless you give a function that chooses a round, such as `lambda now: now` for the last. If a call raises, `otherwise` is skipped. |
| `times`, `rounds`, `task` | Try `"task"` for at most three rounds. Only an agent uses `times`, by default four trials with up to four replacements. |
