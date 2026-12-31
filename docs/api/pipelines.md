# Writing a pipeline

<!-- scripts/api_pages.py makes this page from the docstrings in src/minicomb. Change them, not the page. -->

[All names](README.md) has the list of this and the other pages.

## class Workspace

```python
from minicomb import Workspace
```

An item's folder. Every name is relative to it, with `/` between parts.

A pattern is a name, which covers the file or the folder that has it and everything in that folder, or it has a `*`, which stays within one part of the path, or `**`, which crosses parts. `!` before a pattern leaves out what it covers. Every other character stands for itself.

- `"notes/"`: all that is in this folder
- `"*.md"`: `a.md`, but not `notes/a.md`
- `"**/*.md"`: both
- `"*/"`: all that is in any folder, but not the files and links beside the folders
- `"app/", "!**/__pycache__/"`: `app/` without what Python leaves there

A name that leaves the workspace, directly or through a link, raises [`FileProblem`](pipelines.md#class-fileproblem). Reading and writing follow a link that stays in it. A pattern takes a link for what it is, and does not look behind it.

A `str` names something in the workspace or in a version, and a `Path` something on this computer.

What agents and commands make is on the item's machine. The item's input, and what the pipeline's own code puts into the workspace, is on this computer. A content travels only when the other side needs it. The names and hashes of all files are always here. With Docker, everything is on this computer.

Await every call, except [`at`](pipelines.md#wsat), [`fork`](pipelines.md#wsfork) and [`version`](pipelines.md#wsversion). In a check made with `def`, await none.

### ws.read

```python
await ws.read(name: str) -> str
```

The file as UTF-8 text. Its content comes to this computer if it is not here yet. Raise [`FileProblem`](pipelines.md#class-fileproblem) when the file is missing or is not UTF-8.

### ws.read_bytes

```python
await ws.read_bytes(name: str) -> bytes
```

The content of the file, which comes here as with [`read`](pipelines.md#wsread). Raise [`FileProblem`](pipelines.md#class-fileproblem) when it is missing.

### ws.json

```python
await ws.json(name: str) -> Any
```

The file as JSON. It comes here as with [`read`](pipelines.md#wsread). Raise [`FileProblem`](pipelines.md#class-fileproblem) when it is missing or does not parse.

### ws.write

```python
await ws.write(name: str, content: str | bytes) -> None
```

Write a file, making its folders. What it had before is replaced. The content is kept on this computer, and goes to the item's machine with the next agent or command that starts from these files.

### ws.write_json

```python
await ws.write_json(name: str, value: Any) -> None
```

Write a value as [`json`](pipelines.md#wsjson) reads it, with [`write`](pipelines.md#wswrite). Raise `ValueError` for not-a-number and infinity, which JSON lacks.

### ws.files

```python
await ws.files(*patterns: str) -> list[str]
```

The names of the files and links that any pattern covers, or of all, sorted. No content travels.

```python
pages = await ws.files("**/*.md", "!notes/")
```

### ws.exists

```python
await ws.exists(pattern: str) -> bool
```

Whether there is any such file. A folder with no files in it does not count. No content travels.

### ws.hashes

```python
await ws.hashes(*patterns: str) -> dict[str, str]
```

The SHA-256 of each file [`files`](pipelines.md#wsfiles) lists. A link has `link `, and then that of where it leads. The hashes are known already, so no file is read.

### ws.copy

```python
await ws.copy(
    source: str | Path,
    to: str | None = None,
    *,
    of: Version | Workspace | None = None,
) -> None
```

Make `to` equal a file or a folder. What was there is replaced and not merged.

A `str` source is a name in this workspace, or in `of`, which is a version, a fork or another workspace of the same item. No content is read or sent, so this is quick for a large folder too. The files of a version that a service made, such as `trials.logs`, are on this computer, and are read as with a `Path`.

A `Path` source is a file or folder on this computer. If it is relative, it starts where minicomb was started, and not at the pipeline's file. Each call reads all of it and keeps the contents on this computer. As with [`write`](pipelines.md#wswrite), they go to the item's machine with the next agent or command.

Without `to`, a `Path` gets its last part as its name, and a `str` from `of` keeps its whole name. So `copy(".", of=before)` replaces the whole workspace, and files made since `before` are gone. A `str` without `of` needs `to`, and a `Path` takes no `of`: anything else raises `TypeError`.

Raise [`FileProblem`](pipelines.md#class-fileproblem) when the source is missing. A link is copied as a link.

```python
await ws.copy("draft.md", "final.md")
await ws.copy("task", of=before)  # `before` is an earlier `ws.version`.
await ws.copy(Path(__file__).parent / "template", "task")
```

### ws.remove

```python
await ws.remove(pattern: str) -> None
```

Remove the files that the pattern covers. Removing nothing is fine. Versions and forks keep theirs.

### ws.run

```python
await ws.run(
    command: str,
    *,
    sees: str | Sequence[str] | None = None,
    writes: str | Sequence[str] | None = (),
    timeout_s: float | None = None,
    env: Mapping[str, str] | None = None,
) -> Ran
```

Run `command` in bash, in a private copy of the folder as it is now, which is `/workspace`.

With `sees`, it finds only the files that `sees` or `writes` covers. Only what `writes` covers comes back into the workspace, so without it, nothing does. [`Ran`](pipelines.md#class-ran) lists what became of the files. A nonzero exit is a result and no error, and so is 124 after `timeout_s`.

It has the programs of the image in the settings, and nothing that an agent installed or started for itself. If it writes into a new folder, it has to make that itself.

It runs on the item's machine, and only the contents that are not there yet travel. With Docker, it runs in a new container, which first gets a copy of all files that it finds. When the machine or the connection fails, it runs again from the start, with the files as they were, so what it does outside the sandbox may happen twice.

```python
ran = await ws.run("mkdir -p data && python3 make_data.py", writes="data/", timeout_s=300)
if ran.exit_code:
    raise Reject(ran.stderr)
```

### ws.fetch

```python
await ws.fetch(*patterns: str) -> Path
```

A folder on this computer with a copy of all files, or of those that any pattern covers, for Python that needs one. It is there until the call ends that this is in, and what is changed there reaches nobody. A link that leads out of the workspace is left out. Contents that are not on this computer yet come from the item's machine, so fetch only what you need.

Never call `os.chdir` to work there, because all items of a run share the current folder.

```python
folder = await ws.fetch("data/")
draw_chart(folder / "data/prices.csv", folder / "chart.svg")
await ws.copy(folder / "chart.svg", "images/chart.svg")
```

### ws.at

```python
ws.at(folder: str) -> Workspace
```

The workspace that starts at `folder`, which need not be there yet. It shares its files with this one, so nothing is copied. For an agent, that folder is all of `/workspace`.

### ws.fork

```python
ws.fork() -> Workspace
```

A workspace of its own that starts with the files as they are now. Changes to either do not reach the other. No content is copied, so it costs almost nothing, also with a large folder.

```python
part = ws.fork()
await writer.work(part, "Translate text.md to French, in fr.md.", writes="fr.md")
await ws.copy("fr.md", of=part)
```

### ws.version

```python
ws.version: Version
```

The workspace as it is now. It stays so. No content is copied.

```python
before = ws.version
await author.work(ws, "Make task/ harder.", writes="task/")
if not (await verify(ws, checks)).passed:
    await ws.copy("task", of=before)
```

## @step

```python
from minicomb import step

@step
@step(
    *,
    writes: str | Sequence[str] | None = None,
    input: str | None = None,
)
```

Turn an async function into a [`Step`](pipelines.md#class-step). `writes` are patterns for what the step delivers. Without them, that is everything, and with `writes=()` nothing, which suits a step that only judges. Each plain name in them has to exist at the end, or the item is rejected.

Its first argument is the workspace. It can take more, and return a value. Both have to be made of JSON values, tuples, versions, paths, dataclasses, agents, LLMs, checks or functions, because minicomb compares and saves them. A workspace is none of these, so give it `fork.version`, whose `fork()` is a workspace again. The class of an object that it returns, or a function, has to stand at the top of a module.

Other files that it makes are scratch, and end with it. Its own code may not change a file outside `writes` that was there before, which raises an error.

`input` counts only for a pipeline. It says where the item's own file or folder is in the workspace. Each item then needs a folder if the name ends with a slash, as in `repo/`, and a file otherwise. `./` puts what is in the folder at the top of the workspace. Without `input`, an item may have either or neither, and it is in `input/`.

Await it, as in `await page(ws, "French")`. When a run goes on, a finished step is reused as a whole if it called no [`agent.work`](pipelines.md#agentwork), no [`verify`](pipelines.md#verify), no service and no other step. Otherwise it runs again, and reuses those calls. So put an expensive question or session in a step of its own. [docs/run/record.md](../run/record.md) has the rules.

```python
@step(writes="page.md")
async def page(ws, language):
    await writer.work(ws, f"Write page.md in {language}.", until=[has_title])
```

## class Agent

```python
from minicomb import Agent

Agent(name: str)
```

A model that works in a sandbox. The settings table `agent.<name>` says which model and harness.

- `agent.name: str`

### agent.work

```python
await agent.work(
    ws: Workspace,
    prompt: str,
    *,
    sees: str | Sequence[str] | None = None,
    writes: str | Sequence[str] | None = None,
    until: Sequence[Check | Rubric | tuple[Check | Rubric, ...]] = (),
    reading: Mapping[str, Workspace | Version | Path] | None = None,
    attempts: int | None = None,
    patience: int | None = None,
    check_first: bool = False,
) -> Work
```

Have the agent work on the files of `ws` until the checks pass. This is the loop.

Each attempt is one reply in the same session, followed by the checks. The problems they find are the next message, or a file that it names if they are very long.

`sees` are patterns for the only files that the agent finds, besides those that it may write and the evidence of the checks. `writes` are patterns for what is kept of its work, and each plain name in them has to exist after a reply, or that is a problem. A pattern with `*` may match nothing, so write `notes/**` for a folder that may stay empty. Another file that it changes is put back, and one that it adds is not kept. It is told so, and also what is kept, so the prompt only has to say what to make. Without `sees`, it finds everything, and without `writes`, everything is kept. With `sees`, it needs `writes` too, and each plain name in `sees` has to exist when it starts.

`until` is a list of checks and rubrics. They run in order after each reply, and those in a tuple at the same time. The first with a problem ends the list, so put the cheap ones first. `reading` are folders to read beside the workspace, by name: a `Path` on this computer, a version or a workspace. Each has to hold a file. The agent finds it at `/reading/<name>`, and is told so.

When the last attempt still has problems, `ws` stays as it was and the call raises [`Reject`](pipelines.md#class-reject), with the problems, and the last attempt's files as its `version`. A reply that takes longer than `reply_timeout_s` is stopped, and the checks run on what is there. When a service breaks a reply off, the message is sent again, with the files as they are then. Without `attempts`, there are as many as `run.attempts` in the settings says, which is 3 if nobody sets it. `patience` ends the loop early after that many attempts in a row with the same problems. In a run that goes on with a loop, the last attempt before counts, and none before that. With `check_first`, the checks run before the first reply, which is skipped if they pass and otherwise carries their problems.

```python
work = await writer.work(
    ws,
    "Write page.md from outline.json.",
    sees="outline.json",
    writes="page.md",
    until=[has_title, (links_work, spelling), quality],
    reading={"corpus": Path("corpus")},
)
```

### agent.session

```python
agent.session(
    ws: Workspace,
    *,
    sees: str | Sequence[str] | None = None,
    writes: str | Sequence[str] | None = None,
    reading: Mapping[str, Workspace | Version | Path] | None = None,
) -> Session
```

Open a session. The agent finds `ws` as it is at each message, and after each reply `ws` holds its edits. So it does after a reply that `reply_timeout_s` stopped, because the agent remembers making them. If you cancel `say` yourself, or if it raises, the edits of that reply are lost.

`sees`, `writes` and `reading` are those of [`work`](pipelines.md#agentwork), but a name in `writes` need not exist after a reply. With `writes=()`, nothing is kept.

When a step with a session in it was interrupted, it runs again from its top. [docs/run/record.md](../run/record.md) says when the agent can go on in its session then. Your code has to send the same messages, so put no time and no random number in them.

```python
async with writer.session(ws, writes="plan.md") as session:
    await session.say("Write a plan in plan.md.")
    risks = await session.say("Which risks does it have?")
```

## class LLM

```python
from minicomb import LLM

LLM(name: str)
```

A model called without a sandbox. The settings table `llm.<name>` says which model.

- `llm.name: str`

### llm.ask

```python
await llm.ask(message: str, *, schema: Mapping[str, Any] | None = None) -> Any
```

One message and its reply, as [`session.say`](pipelines.md#sessionsay) gives it. Each call is a new session.

```python
answer = await LLM("editor").ask("Name three birds.", schema={"type": "array", "items": {"type": "string"}})
```

### llm.session

```python
llm.session() -> Session
```

Open a session, in which the LLM remembers what was said. It sees no files, so put what it needs in the message.

## class Decider

```python
from minicomb import Decider

Decider(name: str)
```

A decision model, which answers fixed questions about a text and writes nothing. The settings table `decider.<name>` says which model.

- `decider.name: str`

### decider.ask

```python
await decider.ask(
    about: str | Mapping[str, Any],
    questions: Mapping[str, YesNo | Choice | Score],
) -> dict[str, Answer]
```

Ask all questions about a text, or about JSON, in one request. The answers have the names of the questions.

```python
found = await Decider("triage").ask(
    thread,
    {
        "scriptable": YesNo("Can a script solve it?"),
        "topic": Choice("What is it about?", {"network": "", "storage": "", "other": "anything else"}),
        "clarity": Score("How clear is the thread?", ["vague", "usable", "precise"]),
    },
)
if found["scriptable"].yes < 0.8 or found["topic"].choice == "other":
    raise Reject("not a fit")
```

Each question is answered without the others. Raise [`MinicombError`](pipelines.md#class-minicomberror) when an answer is missing, because the model may refuse a question, and that is no "no".

## @check

```python
from minicomb import check

@check
@check(
    *,
    sees: str | Sequence[str] | None = None,
    writes: str | Sequence[str] = (),
)
```

Turn a function into a [`Check`](pipelines.md#class-check).

The function takes a workspace and yields one string for each problem. It may return one string, a list or None instead. With `async def`, it awaits the workspace's methods. With `def`, it runs in a thread, and the methods wait by themselves, so leave the parameter without a type: [`Workspace`](pipelines.md#class-workspace) would tell a type checker to expect `await`.

A [`FileProblem`](pipelines.md#class-fileproblem) it raises is one more problem, and after a [`TransientError`](pipelines.md#class-transienterror) the whole check runs again. Any other error is the check's own fault, so the item fails instead of sending the error to the agent.

A problem names a file as the check does. So to check a subfolder, use [`at`](pipelines.md#checkat) on the check and not on its workspace: then each problem begins with the folder, and the agent looks in the right one.

A check works on a private copy. `writes` are patterns for files that it leaves as evidence: those it changed, added or removed are changed in the workspace too, whether or not it passed, so the agent and later checks see them. `sees` are patterns for the only files that the copy has besides those. A saved loop or [`verify`](pipelines.md#verify) is reused when nothing changed that its checks see, so say it for a check in a loop that runs beside others. With `sees`, a check that asks for another file that is there raises an error.

```python
@check(writes="logs/")
def builds(ws):
    ran = ws.run("make -C site", timeout_s=300)
    ws.write("logs/make.log", ran.stdout + ran.stderr)
    if ran.exit_code:
        yield "make failed in site/; read logs/make.log"
```

## verify

```python
from minicomb import verify

await verify(
    ws: Workspace,
    checks: Sequence[Check | Rubric | tuple[Check | Rubric, ...]],
) -> Report
```

Run checks once, outside a loop, and report. It raises nothing for a problem; see [`Report.require`](pipelines.md#reportrequire).

If a check raises an error or [`Reject`](pipelines.md#class-reject), but not [`FileProblem`](pipelines.md#class-fileproblem), so does this, and `ws` stays as it was, without any evidence.

```python
(await verify(ws, [answers_agree])).require()
```

## class Rubric

```python
from minicomb import Rubric

Rubric(
    judge: Agent | LLM,
    criteria: Mapping[str, str],
    *,
    name: str = "rubric",
    instruction: str = "",
    points: int = 1,
    minimum_each: int | Mapping[str, int] | None = None,
    minimum_total: int | None = None,
    sees: str | Sequence[str] | None = None,
)
```

Named criteria judged by an agent or an LLM. It is used wherever a check is.

The judge gives each criterion 0 to `points` points, says why, and quotes files as evidence. The rubric passes when every criterion reaches `minimum_each` and the sum reaches `minimum_total`. Without either, every criterion needs full points. A mapping as `minimum_each` gives single criteria a minimum, and the others none. When the rubric fails, each criterion below full points is a problem, with the judge's reason and the passages it quoted. Those that the rubric fails for come first. The `note` has the points in all, what is needed, and the reasons of the others. Once the judge has answered, the [`CheckResult`](pipelines.md#class-checkresult) has the points and the reasons, also when the rubric passes.

The judge answers with one JSON object, its verdict:

```python
{"<criterion>": {"quotes": [{"file": "page.md", "text": "..."}], "why": "...", "points": 2}, ...}
```

A quote has to appear in the file it names, ignoring all white space, and a criterion with points needs one. A verdict that breaks these rules goes back to the judge up to three times. After that, a wrong quote is ignored if its criterion has a right one, and anything else raises [`MinicombError`](pipelines.md#class-minicomberror): a judge that cannot be trusted is not a problem with the files.

Each judgement uses a new session. An agent finds the files in its working folder, and none of its changes is kept. An LLM gets the files in its message, so they must be text and at most 256 KiB in all. Otherwise the item fails, and the reason names the file that does not fit. [`sees`](pipelines.md#rubricsees) are patterns for the only files that the judge gets, and one that covers nothing is a problem.

```python
quality = Rubric(
    LLM("editor"),
    {"clear": "A newcomer can follow page.md.", "complete": "page.md covers every topic in outline.json."},
    points=5,
    minimum_each=3,
    sees=["page.md", "outline.json"],
)
```

Raise `ValueError` for no criteria, for less than one point, for a minimum that is negative or cannot be reached, or when `minimum_each` names something that is not in `criteria`.

- `rubric.name: str`

### rubric.sees

```python
rubric.sees: Patterns
```

The patterns for the only files that the judge gets.

### rubric.at

```python
rubric.at(folder: str) -> Rubric
```

The same rubric for a subfolder. Each of its problems begins with the folder.

## class Answer

```python
from minicomb import Answer
```

What a decider answers to one question. Read [`yes`](pipelines.md#answeryes), [`choice`](pipelines.md#answerchoice) or [`score`](pipelines.md#answerscore), whichever fits the question.

- `answer.kind: Literal['yes', 'choice', 'score']`: Which of the three it has.
- `answer.value: float | str`: What that one gives, for code that treats all questions alike.
- `answer.probabilities: Mapping[str, float]`: For a [`Choice`](pipelines.md#class-choice), how likely each option is, and for a [`Score`](pipelines.md#class-score), each level. Empty for a [`YesNo`](pipelines.md#class-yesno), where [`yes`](pipelines.md#answeryes) says it all, and when the service does not tell.

### answer.yes

```python
answer.yes: float
```

For a [`YesNo`](pipelines.md#class-yesno): how likely a yes is, from 0 to 1.

### answer.choice

```python
answer.choice: str
```

For a [`Choice`](pipelines.md#class-choice): the name of the most likely option.

### answer.score

```python
answer.score: float
```

For a [`Score`](pipelines.md#class-score): from 0 for the first level to 1 for the second, and so on. It is the average over all levels, so it can lie between two.

## class Check

```python
from minicomb import Check
```

A check made from a function by [`check`](pipelines.md#check).

- `check.name: str`
- `check.sees: Patterns`
- `check.writes: Patterns`

### check.at

```python
check.at(folder: str) -> Check
```

The same check for a subfolder, as in `until=[valid.at("task")]`. Each of its problems begins with the folder, so the agent looks in the right place.

### check.bind

```python
check.bind(**arguments: Any) -> Check
```

The same check with some of the function's keyword arguments set. Raise `TypeError` for an unknown one.

Short texts and numbers among them are in its name, as in `tests_pass(parser)`.

```python
until = [has_images.bind(minimum=3)]
```

## class CheckResult

```python
from minicomb import CheckResult

CheckResult(
    name: str,
    passed: bool | None,
    problems: tuple[str, ...] = (),
    scores: Mapping[str, int] | None = None,
    reasons: Mapping[str, str] | None = None,
    note: str = "",
    out_of: int | None = None,
)
```

What one check found. `passed` is None when an earlier group failed first, so the check never ran.

Minicomb saves it in the record, so a check of your own has to give `scores` and `reasons` as plain dictionaries.

- `CheckResult.name: str`
- `CheckResult.passed: bool | None`
- `CheckResult.problems: tuple[str, ...]`
- `CheckResult.scores: Mapping[str, int] | None`: A rubric's points for each criterion.
- `CheckResult.reasons: Mapping[str, str] | None`: Why its judge gave these points, for each criterion, also when the rubric passed.
- `CheckResult.note: str`: What an agent should know besides the problems. A loop puts it after them in its next message. A rubric that failed says how many points it gives and needs, and what is good already.
- `CheckResult.out_of: int | None`: The most points that one criterion can get.

## class Choice

```python
from minicomb import Choice

Choice(question: str, options: Mapping[str, str] | Sequence[str])
```

A question with a fixed set of answers, of which one is right.

- `choice.question: str`
- `choice.options: Mapping[str, str] | Sequence[str]`: The answers, each with what it means, or only their names. A last one such as "none of these" gives a text that fits nowhere a place to go.

## class FileProblem

```python
from minicomb import FileProblem

FileProblem(
    reason: str,
    *,
    problems: Sequence[str] = (),
    version: Version | None = None,
)
```

A workspace file is missing or unreadable, a Dockerfile in it does not build, or a sandbox lacks a folder to download.

Inside a check it counts as a problem the check found. In a step it rejects the item, as any [`Reject`](pipelines.md#class-reject) does.

It is a kind of [`Reject`](pipelines.md#class-reject).

## class Job

```python
from minicomb import Job
```

One call of a service, for the class that does the work.

- `job.folder`: A copy of the files on this computer, for this try alone. No link in it leads out: one that does is an error, because it would send a file of this computer.
- `job.out`: A folder that stays in the record, with every known key replaced. It is empty, except as `Service.resumes` says.
- `job.kept: Version`: The files of `out`, to return: the pipeline can read them, copy them or give them to an agent.
- `job.reusable`: Set it to False when the result says too little, and a later run makes the call again. In a check, that changes nothing: its verdict is saved with the loop or the [`verify`](pipelines.md#verify) around it. If a check cannot judge such a result, let it raise [`TransientError`](pipelines.md#class-transienterror).

### job.model

```python
job.model(agent: Agent) -> tuple[AgentSettings, Endpoint]
```

What an agent's table says, and the address and key of its model, for a program that runs the agent. It has to be the one that the call got as an argument, because the call depends only on that one.

### job.spent

```python
job.spent(*usages: Usage | None, of: AgentSettings | str = "") -> None
```

Say what the service spent, such as `job.spent(Usage(cost_usd=0.02))`. Minicomb adds it to the cost of the run as it is. None means that nobody knows.

`of` is the agent that spent it since one [`model`](pipelines.md#jobmodel), or the ID of another model. If the service knows only the tokens, minicomb estimates what they cost with that model. A [`model`](pipelines.md#jobmodel) without a `spent` has an unknown cost.

### job.tell

```python
job.tell(line: str) -> None
```

Show a line about how it goes, in place of the last one. The final one stays on the pages of the run.

### job.retrying

```python
await job.retrying(part: Callable[[], Awaitable[T]]) -> T
```

Repeat only this part after a [`TransientError`](pipelines.md#class-transienterror), and not what was done and paid for before it.

## json_matches

```python
from minicomb import json_matches

json_matches(name: str, schema: Mapping[str, Any]) -> Check
```

A check that a file is JSON that matches a JSON Schema, with one problem for each mismatch. Of a long value, the problem has the start and the length.

## class MinicombError

```python
from minicomb import MinicombError

MinicombError(text: str, /)
```

The base of every error minicomb raises. One that escapes a pipeline makes the item `failed`, unless it is a [`Reject`](pipelines.md#class-reject).

## open_sandbox

```python
from minicomb import open_sandbox

async with open_sandbox(
    name: str = "default",
    *,
    image: str | None = None,
    build: Workspace | Version | Path | None = None,
    cpus: float | None = None,
    memory_mb: int | None = None,
    network: bool | None = None,
    env: Mapping[str, str] | None = None,
) -> Sandbox
```

Create a clean sandbox, without the item's files, and stop it at the end of the block, whatever happens in it.

The settings table `sandbox.<name>` gives the provider and the values not passed here. `build` is a folder that holds a Dockerfile, and replaces the image. If it does not build, raise [`FileProblem`](pipelines.md#class-fileproblem) with the end of the log, so that a check reports it to the agent. A `build` in the settings that does not build is a [`SettingsError`](pipelines.md#class-settingserror).

Creating it is retried, and so are its `upload` and `download`. Its `exec` is not: if the connection breaks there, a check runs again, and in a step the item fails.

```python
async with open_sandbox(build=ws.at("site"), network=False) as sandbox:
    result = await sandbox.exec("make -C /site", timeout_s=300)
```

## class Ran

```python
from minicomb import Ran

Ran(
    exit_code: int,
    stdout: str,
    stderr: str,
    changed: tuple[str, ...] = (),
    put_back: tuple[str, ...] = (),
    left_out: tuple[str, ...] = (),
)
```

How a command of [`Workspace.run`](pipelines.md#wsrun) ended, and what became of the files. Each list has at most 100 names.

It is a kind of [`ExecResult`](plugins.md#class-execresult).

- `ran.exit_code: int`
- `ran.stdout: str`
- `ran.stderr: str`
- `ran.changed: tuple[str, ...]`: What `writes` covers and the command changed, added or removed. This is in the workspace now.
- `ran.put_back: tuple[str, ...]`: What `writes` does not cover, and the command changed or removed. The workspace has it as it was.
- `ran.left_out: tuple[str, ...]`: What `writes` does not cover, and the command added. The workspace does not get it.

## class Reject

```python
from minicomb import Reject

Reject(
    reason: str,
    *,
    problems: Sequence[str] = (),
    version: Version | None = None,
)
```

Give this item up: its content is not good enough. One that escapes a pipeline makes the item `rejected`.

`problems` are the problems still open, if checks found any. A text is one problem. `version` has the files of the last attempt when a loop ran out of attempts, so a pipeline can catch the rejection and keep some of the work. A check, or your own code, can give one too. Otherwise it is None. This one keeps the draft:

```python
try:
    await writer.work(ws, "Write draft.md.", writes="draft.md", until=[quality])
except Reject as rejection:
    last = rejection.version
    if last is None or not await last.exists("draft.md"):
        raise
    await ws.copy("draft.md", of=last)
```

It is a kind of [`MinicombError`](pipelines.md#class-minicomberror).

## class Report

```python
from minicomb import Report
```

The results of a list of checks, in order.

- `report.results: tuple[CheckResult, ...]`

### report.passed

```python
report.passed: bool
```

Whether every check ran and passed.

### report.problems

```python
report.problems: tuple[str, ...]
```

All problems that the checks found, in order.

### report.as_json

```python
report.as_json() -> dict[str, Any]
```

The report as a JSON value: [`passed`](pipelines.md#reportpassed), and `results` with each check's fields. A result has `out_of` and `reasons` only if a judge gave points, and `note` only if it is not empty.

### report.require

```python
report.require() -> None
```

Raise [`Reject`](pipelines.md#class-reject) with the problems unless the report passed.

## class Score

```python
from minicomb import Score

Score(question: str, levels: Sequence[str])
```

A question about how much or how well, on a scale of your own.

- `score.question: str`
- `score.levels: Sequence[str]`: What each level means, from the lowest to the highest, at least two.

## class Service

```python
from minicomb import Service

await service(
    files: Workspace | Version | Path,
    *args: Any,
    **kwargs: Any,
)
```

Work that a pipeline has done outside its sandboxes, on a copy of some files. Write a subclass, make one object of it beside the pipeline, `render = Render()`, and call that: `await render(ws.at("site"), width=800)`.

`Service[RenderOptions]` says what `options` in the table `[service.<name>]` has to be: a dataclass, which minicomb checks before a run starts, or `dict[str, Any]` for a program that checks them itself. A field can be a `str`, `bool`, `int` or `float`, a `list` of them, a `dict` from `str` to them, `Any`, or one of these `| None`.

A service cannot change the workspace. It returns files, and the pipeline decides what to copy, or which agent gets them as `reading`. Its code runs on this computer, as the pipeline's own does. Each run has an object of its own, so no two runs share what [`run`](pipelines.md#servicerun) keeps in `self`.

Send a copy of `files`, and return what [`run`](pipelines.md#servicerun) returns. A finished call is reused like any other.

Nothing reaches the workspace, and the call goes on when the machine of the item is lost.

- `Service.name: str`: What its table in the settings and its folder in the record are called.
- `Service.keys: Sequence[str]`: The environment variables that it always needs. The settings still have to name them in `pass_env`, so that a person decides which keys go where. A key never belongs in `options`, because the record shows those.
- `Service.resumes: bool`: Whether [`run`](pipelines.md#servicerun) goes on where it was interrupted. Then `job.out` still has what an earlier start of the same call wrote, such as finished parts or the ID of a job elsewhere. If the service got other keys since then, it is empty, as it always is without this, and [`run`](pipelines.md#servicerun) starts anew.
- `Service.options: O`: What the settings say. It is there from [`check`](pipelines.md#servicecheck) on, and not yet when the pipeline's file is imported, so the class can have no `__init__`.
- `Service.env: Mapping[str, str]`: The variables that `pass_env` names, with their values. They are there as long as `options`.

### Service.check

```python
def check(self) -> None: ...
```

Raise [`SettingsError`](pipelines.md#class-settingserror) for `options` and `env` that cannot work. It is called before a run starts. Most services need none.

### Service.check_agent

```python
async def check_agent(self, agent: AgentSettings, provider: ProviderSettings) -> None: ...
```

Raise [`SettingsError`](pipelines.md#class-settingserror) for an agent that this service cannot run. It is called before a run starts, for each agent whose table names the service.

### Service.run

```python
async def run(self, job: Job, *args: Any, **kwargs: Any) -> Any: ...
```

Do the work, with any arguments and any result that a saved call can have. A version can be an argument only if a service made it, because any other is on the machine of the item, which may be lost by then. What a service made for another item has to be copied into the workspace first, with [`ws.copy`](pipelines.md#wscopy).

Raise [`TransientError`](pipelines.md#class-transienterror) for what may pass, and minicomb calls it again with a new copy.

It has to be idempotent: it can start again after an error, Ctrl-C or a crash, also when its work was already done and only the result got lost. So starting twice may cost time or money, but must do no harm, such as sending something twice.

## class Session

```python
from minicomb import Session
```

A session that you drive yourself. The end of the step or check closes it, and so does `async with`.

### session.say

```python
await session.say(message: str, *, schema: Mapping[str, Any] | None = None) -> Any
```

Send a message and return the reply's text.

With `schema`, return the reply as a JSON value that matches it. A reply that does not match goes back with its problems, up to three times, and then raises [`MinicombError`](pipelines.md#class-minicomberror). An agent finds the schema in its message. If the schema is not of an object, such as that of a list, an LLM is asked for an object with it in the field `value`, because some models give only objects.

Raise [`MinicombError`](pipelines.md#class-minicomberror) for an agent's reply that took longer than `reply_timeout_s`, and for an LLM's reply that its output limit cut off. With `schema`, such a reply goes back like one that does not match.

### session.close

```python
await session.close() -> None
```

End the session before its step does. A reply that has not come yet is given up.

## class SettingsError

```python
from minicomb import SettingsError

SettingsError(text: str, /)
```

The settings, the pipeline reference or the command line is wrong. Raised before any item starts.

Some mistakes are found later, when an item first uses what they are about: an agent, LLM or sandbox that does not exist, a `build` that does not build, and what [docs/run/settings.md](../run/settings.md) lists.

It is a kind of [`MinicombError`](pipelines.md#class-minicomberror).

## class Step

```python
from minicomb import Step

await step(ws: Workspace, *args: Any, **kwargs: Any)
```

An async function over a workspace. Calling it runs it within the current run.

The function works on a private copy of the workspace. When it has returned, what it changed and `writes` covers lands on the workspace, and other files that it made end with the step. If anything raises, the workspace stays as it was. Each plain name in `writes` has to exist then, or the item is rejected. Calls still running inside the step when it ends are cancelled.

Run the step and return what the function returns.

Raise [`MinicombError`](pipelines.md#class-minicomberror) outside a run, [`WorkspaceBusy`](pipelines.md#class-workspacebusy) when a call that runs may write the same files, and `TypeError` for an argument or a value of a type that minicomb cannot save. [`step`](pipelines.md#step) lists what it can.

- `step.name: str`
- `step.writes: Patterns`
- `step.input: str | None`: Where the file or folder of an item goes when this step is the pipeline. With None, that is `input/`.

## class TransientError

```python
from minicomb import TransientError

TransientError(text: str, /)
```

Something outside the pipeline failed and may work if tried again, such as an overloaded endpoint.

Plug-ins raise it. Minicomb retries the operation; when no retry remains, the item is `failed`.

It is a kind of [`MinicombError`](pipelines.md#class-minicomberror).

## class Version

```python
from minicomb import Version
```

The files of a workspace at one moment, or a folder that a service made. Its methods are those of [`Workspace`](pipelines.md#class-workspace) that change nothing. The files that a service made are on this computer, so to read them, nothing travels.

- `version.source: Files`
- `version.folder: str`

### version.read

```python
await version.read(name: str) -> str
```

As [`ws.read`](pipelines.md#wsread).

### version.read_bytes

```python
await version.read_bytes(name: str) -> bytes
```

As [`ws.read_bytes`](pipelines.md#wsread_bytes).

### version.json

```python
await version.json(name: str) -> Any
```

As [`ws.json`](pipelines.md#wsjson).

### version.files

```python
await version.files(*patterns: str) -> list[str]
```

As [`ws.files`](pipelines.md#wsfiles).

### version.exists

```python
await version.exists(pattern: str) -> bool
```

As [`ws.exists`](pipelines.md#wsexists).

### version.hashes

```python
await version.hashes(*patterns: str) -> dict[str, str]
```

As [`ws.hashes`](pipelines.md#wshashes). If a service made the files, this reads them.

### version.fetch

```python
await version.fetch(*patterns: str) -> Path
```

As [`ws.fetch`](pipelines.md#wsfetch).

### version.at

```python
version.at(folder: str) -> Version
```

This version, seen from a subfolder, as with [`ws.at`](pipelines.md#wsat).

### version.fork

```python
version.fork() -> Workspace
```

A workspace that starts with these files. What changes there reaches nobody.

## class Work

```python
from minicomb import Work
```

How a loop ended when it passed.

- `work.attempts: int`: How many it took. It is 0 when `check_first` found nothing to do.
- `work.text: str`: The agent's last message. It is empty when the files passed before the agent was asked anything.
- `work.report: Report`: What the checks in `until` said last, with a rubric's points and reasons.

## class WorkspaceBusy

```python
from minicomb import WorkspaceBusy

WorkspaceBusy(text: str, /)
```

Two calls that run at the same time may change the same file, or did. Say with `writes` what each of them writes, or give each its own fork.

It is a kind of [`MinicombError`](pipelines.md#class-minicomberror).

## class YesNo

```python
from minicomb import YesNo

YesNo(question: str, yes: str = "", no: str = "")
```

A question that is answered with yes or no, such as "Can a script solve it?".

- `YesNo.question: str`
- `YesNo.yes: str`: When it is a yes, if the question does not make that clear.
- `YesNo.no: str`
