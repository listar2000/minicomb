# Writing a pipeline

For anyone writing a pipeline. This page says which call to use for what, and how they work together. The [API reference](../api/README.md) has the rules of each, and so has `minicomb api ws.copy` in a terminal. [Under the hood](under-the-hood.md) says in less than ten minutes what happens while a pipeline runs, and which way of writing one makes good use of it.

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


@step(writes=["question.md", "answers/"], input="text.md")
async def quiz(ws):
    ask = "Write a question about text.md whose answer is a number, in question.md."
    await author.work(ws, ask, writes="question.md")
    await gather(answer(ws, 1), answer(ws, 2))
    (await verify(ws, [answers_agree])).require()
```

## Workspaces

`ws` is the folder that an item works in, with [its input](#inputs) in it. [Its calls](../api/README.md#writing-a-pipeline), such as `read`, `write`, `files` and `copy`, do what they say. The files may be on another machine, so you await each call that reads or changes them, as in `await ws.read("notes.md")`, but not `ws.at`, `ws.fork` or `ws.version`.

A file that is missing or does not parse raises `FileProblem`. Inside a check that becomes a problem for the agent to fix. In a step it rejects the item, because the input is bad.

A name stands for a file, or for a folder with everything in it. [Patterns](../api/pipelines.md#class-workspace) with `*` and `!` do more: `ws.files("**/*.md", "!notes/")` finds the Markdown files at every depth, except in `notes/`. `ws.at("task")` is the same files, seen from a subfolder.

For `copy`, a string names something in the workspace or in a version, and a `Path` something on your computer. A `Path` means the same for `reading`, services and `open_sandbox`, which also take a workspace or a version. So to start from a folder beside your pipeline, write `await ws.copy(Path(__file__).parent / "template", "task")`. [`ws.copy`](../api/pipelines.md#wscopy) says what each kind costs.

Python code that needs real files, such as a library that draws, gets a copy of them on your computer with [`ws.fetch`](../api/pipelines.md#wsfetch).

## Inputs

An item starts from [a prompt, a file or a folder](../run/cli.md#the-input-file), or from a prompt with one of the two.

**The prompt is an argument** of the pipeline, called `prompt`. The text around it belongs to the pipeline, and the item brings only its own part:

```python
@step(writes="image.png")
async def draw(ws, prompt):
    ask = f"Draw this as image.png, 1024 x 1024 pixels, without any text in it.\n\n{prompt}"
    await painter.work(ws, ask, writes="image.png", until=[looks_right])
```

With `draw(ws, prompt)`, each item needs a prompt, and with `draw(ws, prompt=None)`, it may have one. With `draw(ws)`, none may have one.

**A file or a folder is in `input/`,** or where `input=` says. A name with a slash at the end takes only folders, and any other only files:

| In the pipeline | With the file `briefs/contracts.pdf` | With the folder `repos/csvq` |
| --- | --- | --- |
| `@step` | `input/contracts.pdf` | `input/README.md`, … |
| `@step(input="repo/")` | An error before the run starts | `repo/README.md`, … |
| `@step(input="brief.pdf")` | `brief.pdf`, whatever its name was | An error before the run starts |
| `@step(input="./")` | An error before the run starts | `README.md`, … |

This counts only for the step that you run. When another step calls it, `input=` does nothing. Without `writes`, the input is part of the [output](../run/record.md) too.

## What a call sees and writes

- **`sees`** is what is there. An agent finds no trace of any other file, not even its name, so hide what would give an answer away. It also sees what it may write, and what its checks may write as evidence.
- **`writes`** is what is kept. If an agent changes or removes another file, minicomb puts it back. If it adds one elsewhere, the workspace never gets it. You need no check for it. For a folder with Python code, write `writes=["app/", "!**/__pycache__/"]`.

Without `sees`, everything is there. Without `writes`, everything that an agent does is kept, and nothing that a check, a judge or a command does. An agent with `sees` [needs `writes` too](../api/pipelines.md#agentwork).

## Steps

What a step `writes` reaches the workspace when it returns, all of it at once. If it raises, nothing does. Other files that it or its agents make are scratch, and end with it. What the pipeline's own step `writes` is the item's [output](../run/record.md).

A step can take more arguments than the workspace, and return a value, [if minicomb can save them](../api/pipelines.md#step). `minicomb show` shows what the pipeline returned.

A review whose criteria you still change should be a step of its own. In the author's `until`, new criteria would make all of its work [again](../run/record.md#resuming). So put the review behind the loop, and give the author what it finds:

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

The agent works until it stops, then the checks run. That is an attempt. If they find problems, the problems are the agent's next message, in the same session. The list runs in order and stops at the first entry with a problem, so put cheap checks first. Checks in a tuple run at the same time.

If the last attempt still has problems, the call raises `Reject`, and the workspace stays as it was. A pipeline can catch [the rejection](../api/pipelines.md#class-reject), and keep part of the agent's last version.

[`agent.work`](../api/pipelines.md#agentwork) can also skip an agent whose files already pass, give up early, and show the agent a folder of your computer.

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

A call that starts while others still work may find other files of theirs when a run goes on, and then it is made again. A fork prevents that, and so does saying what the call and its checks see, as in `@check(sees="answers/")`.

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

A version has `fork()` too, for example to go on from `rejection.version`.

## Checks

A check yields one sentence for each problem. Write it for the agent that has to fix it: name the file, and say what was found and what is needed. Yielding nothing means the files pass. With `def`, a check needs no `await`, and may compute for a long time. With `async def`, you await each call as in a step.

A check works on a copy of its own, so it can build and change things without harm. What its `writes` covers is kept, whether it passes or not. That is its evidence: the agent and the next entries of the list find it in the workspace. A long log belongs there, as [this check](../api/pipelines.md#check) does it.

[`has_images.bind(minimum=3)`](../api/pipelines.md#checkbind) sets an argument of a check, [`valid.at("task")`](../api/pipelines.md#checkat) gives it a subfolder, and [`json_matches`](../api/pipelines.md#json_matches) checks a JSON Schema.

An error in a check means that the check is broken, so the item fails, and the agent hears nothing. `Reject` rejects the item at once.

## Running commands

`await ws.run("python3 make_data.py", writes="data/")` runs a command in the folder, and keeps only what `writes` names. It has the programs of the image in your [settings](../run/settings.md), and nothing that an agent installed. It may run twice when its machine fails, so [read what that means](../api/pipelines.md#wsrun) before it changes something outside the sandbox.

To prove that something works where nobody has touched anything, open a new sandbox with [`open_sandbox`](../api/pipelines.md#open_sandbox), for example from a Dockerfile in the workspace.

## Rubrics

A [rubric](../api/pipelines.md#class-rubric) is a check that a model decides: an `LLM` for a few text files, or an `Agent` that can explore and run something. It has named criteria, and says how many points each needs. The judge must quote the files, and minicomb confirms that each quote is there.

The judge finds only the files that `sees` names, so leave out what it should not know, such as the solution when it has to say whether a task is clear.

A careful judge finds some small fault in almost everything, so with one point, a criterion such as "nothing in page.md is wrong" hardly ever gets it. Give it two or three, and say in the criterion what each number means, as in "1: only small slips. 2: nothing is wrong."

`await verify(ws, [(quality,) * 3])` asks the judge three times at once, each time in a new session. The report passes if all three do. If two are enough, count them in its [`results`](../api/pipelines.md#class-report), which also have the judge's scores and reasons. After a loop, `work.report` is the last report.

## Deciders

To sort, filter or route many texts, ask a [`Decider`](../api/pipelines.md#class-decider). It answers questions such as "Can a script solve it?" with a probability, for far less than an LLM costs. [Deciders](deciders.md) says how to use one.

## Sessions

[`agent.session(ws)`](../api/pipelines.md#agentsession) and [`llm.session()`](../api/pipelines.md#llmsession) open a session that you drive with `await session.say(...)`. [`llm.ask(...)`](../api/pipelines.md#llmask) is for one question. Pass `schema=` to get JSON back.

A step with a session in it runs again from the top when it was interrupted. An agent then [goes on in its session](../run/record.md#sessions-that-go-on), and does not repeat a reply that a save has, as long as your code sends the same messages.

## Services

A service does work outside the item's sandboxes, on a copy of one folder, such as `pictures = await render(ws.at("site"), width=800)`. Its result is saved like that of other calls. [Write a service](services.md) says how to make one.

## Harbor tasks

`minicomb.harbor` has [checks for tasks](../api/harbor.md), as in `until=[valid, (oracle_passes, noop_fails, solution_fails("wrong/typo.sh"))]`. `valid` only reads the files, so put it first. The others run a trial each. A task that [a model grades](harbor.md#tasks-that-a-model-grades) needs other checks.

`trials = await solve(ws.at("task"), solver, times=4)` has a model try the task four times, and `trials.pass_rate` is the share of trials that passed. [Settings](../run/settings.md#solvers) says how to describe a solver, and [`solve`](../api/harbor.md#solve) how to give an agent the trials to read. Before you run tasks that you don't trust, read [what a task can reach](harbor.md#keys).

## Prompts, task files and checks

Import what you need from [`minicomb.components`](../api/components.md), or copy [a function](../../src/minicomb/components/) into your pipeline and change it. See [Business apps](../../examples/business-apps/pipeline.py) for an example.

```python
from minicomb.components import name_task, pack, prompts
from minicomb.components.harbor import explain_failures, proven
```

- With `prompt = prompts(HERE / "prompts")`, `prompt("requests", count=10)` reads `prompts/requests.md` and puts `10` in each `$count`. If the pipeline [takes a prompt](#inputs), call the reader `prompt_from` as in [Thread mining](../../examples/thread-mining/pipeline.py).
- `await pack(ws, HERE / "template", "task", fill={"name": name}, files={"solution": "draft"})` replaces `task/` with the template, fills `$name` in `instruction.md` and `task.toml`, then copies `draft` to `task/solution` unchanged.
- `await ws.copy("task", await name_task(ws, "Course Enrollment"))` copies the finished task to a folder such as `task-course-enrollment-1a2b3c4d`. Choose a title that gives nothing away if the solver can see the folder name.
- `until=proven("task", wrong="near-miss.sh")` gives you the [Harbor checks](#harbor-tasks). Put your own beside them, as in `until=[packaged, *proven("task")]`.
- After `solve`, `why = await explain_failures(ws, trials, judge)` asks an agent about each valid trial of `task/` that failed. For example, `why["trial-2"]` might be `{"cause": "task", "why": "test_order requires a sort order the instruction leaves open."}`. Never show the reasons to a solver. They can give the solution away.

[The reference](../api/components.md) has the rules of each, such as how prompts share values, and how a template keeps a dollar sign or a key.

### Revising a task

[`harden`](../api/components.md#harden) tries a task with a solver. The default rule, `hard_but_fair`, stops when some valid trials passed, some failed and the judge explained every failure without finding fault with the task.

```python
from minicomb.components.harbor import harden, proven


async def revise(ws, reminder, now):
    await author.work(ws, reminder, writes="task/", until=proven("task"), reading={"trials": now.trials.logs})


end = await harden(ws, solver, revise, judge=judge)
```

With an agent as solver, budget for `times` trials per round, the judge and a revision between rounds. If a step takes `now`, raising `rounds` changes `now.of` and the step runs again.

`end.task` is a version of the whole workspace after the solver and before the judge. Follow `end.before` for earlier rounds. Only the task folder from the chosen round comes back. Notes outside it stay on the fork. For both `explain_failures` and `harden`, use `task="."` if the whole workspace is the task.

| Argument | What you can change |
| --- | --- |
| `solver` | Give an agent or an async function `solver(ws)` that returns `Trials` with at least one valid trial. It can choose a variant and leave it in the task. |
| `judge` | Give an agent for `explain_failures` or an async function `judge(ws, now)` that returns the same kind of answer. The function can revise the task even when all trials passed. |
| `revise` | Prepare the next round as above, or pass `None` if the judge revises or there is only one round. |
| `until` | Give a plain function of the current `Round` that returns a bool, such as `lambda now: 1 <= now.trials.passes <= 2`. With your own rule you can leave out the judge or allow more passes when `now.is_last`. |
| `remind` | A rule with a lower limit needs its own `remind(now)` because `what_was_wrong` treats any mixed result as too easy unless the judge blames the task. |
| `otherwise` | If the last round still fails your rule, `harden` raises `Reject` unless you give a function that chooses a round, such as `lambda now: now` for the last. If a call raises, `otherwise` is skipped. |
| `times`, `rounds`, `task` | Try `"task"` for at most three rounds. Only an agent uses `times`, by default four trials with up to four replacements. |
