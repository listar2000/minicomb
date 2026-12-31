# Writing a pipeline

Which call to use for what, and how they work together. The [API reference](../api/README.md) has the rules of each, and so has `minicomb api ws.copy` in a terminal. [Under the hood](under-the-hood.md) says what happens meanwhile.

A pipeline is an async function over a folder. Agents edit files in the folder, and checks read them. In this one, an agent writes a question about a text, and two others answer it at the same time. Neither finds the other's answer. If they agree, the question is clear:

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

A string names something in the workspace, and a `Path` something on your computer. So to start from a folder beside your pipeline, write `await ws.copy(Path(__file__).parent / "template", "task")`. For Python code that needs real files, such as a library that draws, [`ws.fetch`](../api/pipelines.md#wsfetch) copies them to your computer. For `reading` and a service, name a folder of the workspace with `ws.at("task")`, as in `open_sandbox(build=ws.at("task"))`.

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

- **`sees`** is what is there. An agent finds no trace of any other file, not even its name, so hide what would give an answer away. It also sees what it may write, and what its checks may write, even before they run.
- **`writes`** is what is kept. Another file that an agent changes is put back, and one that it adds never reaches the workspace, so you need no check for that. For a folder with Python code, write `writes=["app/", "!**/__pycache__/"]`.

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

Raise `Reject("why")` to give an item up. When a step ends, minicomb cancels the calls that are still running inside it, so do not catch `asyncio.CancelledError` and go on.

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

[`agent.work`](../api/pipelines.md#agentwork) can also skip an agent whose files already pass, give up early, and show the agent a folder of your computer. It returns the last reply and, as `work.report`, what the checks found.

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

`await verify(ws, [(quality,) * 3])` asks the judge three times at once, each time in a new session. The report passes if all three do. If two are enough, count them in its [`results`](../api/pipelines.md#class-report), which also have the judge's scores and reasons.

## Other ways to ask, and other places to work

| You want | Use |
| --- | --- |
| To sort, filter or route many texts, for far less than an LLM costs | A [decider](deciders.md) |
| To ask an LLM one question | [`llm.ask(...)`](../api/pipelines.md#llmask) |
| To drive a conversation yourself | [A session](#sessions) |
| Work outside the item's sandboxes, such as a renderer or a machine to train on | [A service](services.md) |
| A model to try a Harbor task, and checks for one | [`solve`](harbor.md) and [its checks](../api/harbor.md), such as `until=[valid, (oracle_passes, noop_fails)]` |

**All of these checks but `valid` run trials,** and so do `solve`, `proven` and `harden`. Trials run where `[service.harbor.options]` says, and by default that is Docker on your computer, wherever your agents work. There, a task's Compose file can mount your folders, so [read this](harbor.md#keys) before you run tasks that you don't trust.

### Sessions

[`agent.session(ws)`](../api/pipelines.md#agentsession) and [`llm.session()`](../api/pipelines.md#llmsession) open a session that you drive with `await session.say(...)`. Pass `schema=` to get JSON back.

A step with a session in it runs again from the top when it was interrupted. An agent then [goes on in its session](../run/record.md#sessions-that-go-on), and does not repeat a reply that a save has, as long as your code sends the same messages.

## Prompts, task files and checks

Import what you need from [`minicomb.components`](../api/components.md), or copy [a function](../../src/minicomb/components/) into your pipeline and change it. [Business apps](../../examples/business-apps/pipeline.py) uses most of them.

```python
from minicomb.components import name_task, pack, prompts
from minicomb.components.harbor import explain_failures, proven

prompt_from = prompts(HERE / "prompts")
```

- `prompt_from("requests", count=10)` reads `prompts/requests.md` and puts `10` in each `$count`.
- `await pack(ws, HERE / "template", "task", fill={"name": name}, files={"solution": "draft"})` replaces `task/` with the template, fills `$name` in `instruction.md` and `task.toml`, then copies `draft` to `task/solution` unchanged.
- `until=proven("task", wrong="near-miss.sh")` has the task's own solution pass, and no work and the near miss fail. Put your own checks beside them, as in `until=[packaged, *proven("task")]`.
- After `solve`, `why = await explain_failures(ws, trials, judge)` asks an agent about each valid trial of `task/` that failed. For example, `why["trial-2"]` might be `{"cause": "task", "why": "test_order requires a sort order the instruction leaves open."}`. Never show the reasons to a solver. They can give the solution away.
- `await ws.copy("task", await name_task(ws, "Course Enrollment"))` copies the finished task to a folder such as `task-course-enrollment-1a2b3c4d`. Choose a title that gives nothing away if the solver can see the folder name.

### Revising a task

[`harden`](../api/components.md#harden) tries a task with a solver. The default rule, `hard_but_fair`, stops when some valid trials passed, some failed and the judge explained every failure without finding fault with the task.

```python
from minicomb.components.harbor import harden, proven


async def revise(ws, reminder, now):
    await author.work(ws, reminder, writes="task/", until=proven("task"), reading={"trials": now.trials.logs})


end = await harden(ws, solver, revise, judge=judge)
```

With an agent as solver, budget for `times` trials per round and up to as many again that replace invalid ones, the judge and a revision between rounds. If no round holds, `harden` raises `Reject`, unless `otherwise` chooses one, such as `lambda now: now` for the last.

You can give a [rule of your own](../api/components.md#harden) with `until`, such as `lambda now: 1 <= now.trials.passes <= 2`, and functions in place of the solver and the judge.

`end.task` is a version of the whole workspace after the solver and before the judge. Follow `end.before` for earlier rounds. Only the task folder from the chosen round comes back. Notes outside it stay on the fork.
