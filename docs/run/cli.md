# Command line

`--help` after a command shows what it takes. This page says what the commands do beyond that, and how to read what they show.

- **Commands:** [run](#minicomb-run-pipeline-path), [resume](#minicomb-resume-name), [pause](#minicomb-pause-name), [show](#minicomb-show-name-attempt), [export](#minicomb-export-name---to-folder), [api](#minicomb-api-name), [providers](#minicomb-providers-add-name)
- **What goes in:** [the input file](#the-input-file), [short ways to start](#short-ways-to-start), [names](#names)
- **What they show:** the page of [a run](#the-page-of-a-run), [an item](#the-page-of-an-item) and [an attempt](#the-page-of-an-attempt), [a graph](#a-run-as-a-graph), [JSON](#as-json), [plain lines](#when-the-output-is-not-a-terminal)

## `minicomb run PIPELINE [PATH...]`

Starts a run, and shows its [name](#names) as soon as it is there. `PIPELINE` is `file.py:name` or `package.module:name`. The items come from [an input file](#the-input-file), or from [what you type](#short-ways-to-start). The same command typed again starts another run.

| Option | What it does |
| --- | --- |
| `-p PROMPT` | An item with this prompt. It can be repeated. |
| `-i FILE` | Take the items from this [input file](#the-input-file). |
| `--settings FILE` | Use this settings file. |
| `--set KEY=VALUE` | Override a [setting](settings.md). It can be repeated. |
| `--at-once N` | Run this many items at the same time. |
| `--dry` | Check the items and [the settings](settings.md#what-is-checked-before-a-run-starts), print the input file with the keys in it replaced, and start no item. This can ask a decider or an LLM one short question. The settings and notes go to the standard error output, so `--dry > inputs.json` saves the input file. |

A `note:` before the run points out what is probably a mistake, such as a model that its service does not list. The run starts anyway.

**The record gets a copy of every file and folder** before the first item starts. From then on you can change or delete yours. The record grows by their size, and a run for which the disk is too small doesn't start. If a folder has your records in it, as with `minicomb run pipeline.py:check .`, the copy is without `records/runs/`.

**The copy is without your `.env`:** the two files that minicomb [reads](settings.md#what-overrides-what), beside your settings and in `~/.minicomb/`, the one in the folder where you are, and what any of these links to. **Any other `.env` is copied.** Keys that minicomb knows are replaced, as [everywhere in a record](record.md#record). A file whose name holds one can't be kept, so then nothing starts.

**Ctrl-C is safe.** It [pauses](record.md#pausing) the items that are running, as `kill` and closing the terminal do. To let a run outlive its terminal, start it with `nohup`. If your own code hangs, press Ctrl-C again after a second.

**After three items in a row that failed for the same reason, no more start,** because each further one would mostly fail in the same way. A plan may be used up, a key withdrawn, or the pipeline has a mistake. Those that run go on as far as they can, and then the run ends with that reason:

```text
No more items start, because several in a row failed like this: https://plans.example.com/v1: HTTP 429, come back in
1:57:32: The usage limit has been reached (trips.py:31, in draft)
380 items are left.
```

`minicomb resume` goes on later, first with the items that are left, and then with those that failed. Minicomb does not wait for a plan by itself, because that can take days.

The exit code is 0 when every item is done, 1 when one is not or you stopped the run, and 2 for a mistake in the command or settings. An item that another command has taken doesn't count.

### Trying a pipeline

`--dry` finds mistakes in the items and [the settings](settings.md#what-is-checked-before-a-run-starts), for the price of a short question at most to each model. Then run a single item with cheap models, as with `--set agent.writer.model=vercel:anthropic/claude-haiku-5.5` and `--set llm.editor.model=…`.

`minicomb show` has [what the models cost](#the-page-of-a-run) for the run and each item, and `minicomb show ITEM` for each attempt. What Modal or Sail charges for the sandboxes is not in it.

### The input file

It lists the items of a run:

```json
{"items": [
  {"prompt": "Only the parser", "folder": "repos/csvq"},
  {"prompt": "Only the printer", "folder": "repos/regexp-tree", "output": "printer"}
]}
```

| Field | What it is | If you leave it out |
| --- | --- | --- |
| `prompt` | Text, written here | The item has no prompt |
| `file` | A path to one file | No file |
| `folder` | A path to one folder | No folder |
| `output` | The name of its folder when you [export](#minicomb-export-name---to-folder) it | The [name](#names) of the item |

A path starts at the folder of the input file, or is absolute. An entry may have a prompt, and a file or a folder, but not both of these. `{}` is an item without input. All entries need the same shape, so if one has a prompt and a folder, each has. What they need is up to [the pipeline](../write/pipelines.md#inputs). Two equal entries are two items. Minicomb checks all entries before anything starts.

### Short ways to start

| You type, after `minicomb run pipeline.py:draw` | The input file it becomes |
| --- | --- |
| `-p "a cat" -p "a fox"` | `{"items": [{"prompt": "a cat"}, {"prompt": "a fox"}]}` |
| `a.pdf b.pdf` | `{"items": [{"file": "/home/me/a.pdf"}, {"file": "/home/me/b.pdf"}]}` |
| `repos/*/` | `{"items": [{"folder": "/home/me/repos/csvq"}, {"folder": "/home/me/repos/regexp-tree"}]}` |
| `-p "Only the parser" repos/csvq` | `{"items": [{"prompt": "Only the parser", "folder": "/home/me/repos/csvq"}]}` |
| nothing | `{"items": [{}]}` |

Each path is one item, so `repos/` is one item, and `repos/*/` is one for each folder in it. One prompt with one path is one item. For several items with a prompt and a path each, write an input file.

A prompt that begins like an option, such as `--dry`, goes into an input file too. A path that begins with a dash comes last, after two dashes: `minicomb run pipeline.py:draw -- -plan.md`.

## Names

Each run and each item gets a name of three words, such as `brave-silver-otter`, drawn at random. A name means one thing in a folder of records, so a command needs nothing else to find a run or an item.

- **The beginning is enough** if only one name has it: `minicomb show happy-winter`. If several do, the command names them and does nothing. In a script, write the whole name, because a later run may get one that begins in the same way.
- **Without a name,** `resume`, `pause`, `show` and `export` take the run that was started last, and name it.
- **The records are in `records/`** in the folder where you are. `--records FOLDER` names another one, for each command.

`minicomb show --all` lists all runs. `minicomb show` lists the items of the last one, each with what it started from: the name of its file or folder, and the beginning of its prompt. `minicomb show --json` also has those that a page with more than 20 of them only counts.

## `minicomb resume [NAME]`

Goes on with a run, or with one item. The record has the inputs and the command, and the pipeline and the settings are read again from where they were. It takes each item that is waiting or paused, that was cut off, or that `failed`, and says first how many these are. What it can reuse depends on [what each call uses](record.md#resuming).

| Option | What it does |
| --- | --- |
| `--rejected` | Also take items that ended `rejected`. |
| `--redo STEP` | Make this step again, with all that is inside it, in each item that called it, however that ended. An item that was done has no output until it is done again. It can be repeated. |
| `--set KEY=VALUE` | Override a setting, on top of what `run` was given. It stays so for these items when you resume them again. It can be repeated. |
| `--at-once N` | Work on this many items at the same time. This holds for one command only. |

**The pipeline and the settings are read again,** from the files that `run` used, in the folder where you typed it. So you can repair them first. If one of the files is gone, nothing starts. If you moved your project, so that the whole folder is gone, run `resume` in the new one. One command takes only items that were started in the same folder. Code of a pipeline that opens a file by a relative path always looks where you are, so begin such a path with `Path(__file__).parent`.

**Items with different keys don't go on together,** such as when you gave one of them another variable in `pass_env` with `--set`. Minicomb starts nothing then, and names the items that you have to resume by themselves.

**[Several commands](record.md#several-commands-at-the-same-time) can work in one record.** Each leaves alone what another one works on, and says so. If that is all that is left, it starts nothing, and the exit code is 2.

The exit code is 0 when every item that it went on with is done, also if there was none. It is 1 when one is not or you stopped it, and 2 for a mistake. So 0 doesn't say that every item of the run is done: a rejected one stays rejected by default.

## `minicomb pause [NAME]`

[Pauses](record.md#pausing) a run, or one item: each item that has not ended is saved, and its sandboxes stop. It works from another terminal, whichever command is running the items. `minicomb resume` goes on with them.

The command waits until that has happened, which takes up to two minutes for a last save, or longer if something hangs. After five minutes, or when you press Ctrl-C, it stops waiting and says which items are not paused yet. That does not take the request back. Ctrl-C can take up to two minutes if the sandboxes that a killed command left do not stop.

The exit code is 0, or 2 for a mistake, or if there is nothing to pause. It is 1 if the pause is not complete, or minicomb cannot be sure. Then read each `note:`. Work may be missing from the last save, and a sandbox or a service may still be running and cost money.

## `minicomb show [NAME [ATTEMPT]]`

Shows the [page of a run](#the-page-of-a-run), the [page of an item](#the-page-of-an-item), or all that happened in [one attempt](#the-page-of-an-attempt). It also works while the run goes on.

| Option | What it does |
| --- | --- |
| `--follow` | Keeps up with a run from another terminal, as `run` does, until no command works on it any more. With an item, it follows that one and shows what its agent does. Ctrl-C stops only the page. Does not go with an attempt or `--json`. |
| `--all` | Lists all runs in the folder of records, the last one first: when each was started, its time and cost, and how its items stand. Goes only with `--records`. |
| `--graph` | Draws a run [as a graph](#a-run-as-a-graph), also with `--follow`. |
| `--json` | Prints everything [for a script](#as-json). |

The exit code is 0, or 2 if there is no such run, item or attempt. With `--follow`, it is that of the run or the item: 1 if something is not done.

## `minicomb export [NAME] --to FOLDER`

Copies the [output](../glossary.md#output) of an item to a folder of its own in `FOLDER`. For a run, or without a name, it does so for every item that is done:

```text
$ minicomb export --to guides
5 outputs of brave-silver-otter are in guides/, each in a folder of its own.
1 rejected item has none.

$ ls guides
brave-old-kestrel  calm-red-heron  quiet-tan-badger  shy-blue-osprey  swift-grey-fox
```

The folder has the name that the [input file](#the-input-file) gives as `output`, or else the name of the item. Wait until the command has finished. If one of the folders is there already, or you press Ctrl-C while it copies, none of them is made. An item that a command is working on counts as running.

For an item, `--version VERSION` copies all files that it had at one [version](../glossary.md#version), in the same way. The [page of the item](#the-page-of-an-item) lists the versions, also those that the checks turned down. The beginning of an ID is enough. This also works for an item that is not done.

For a version, `export` starts a small sandbox from the item's last [save](../glossary.md#save). That takes a few seconds, needs the key of the sandbox provider if it has one, and works [for 30 days](record.md#every-version-of-the-files). A version that was made a moment ago may not be in a save yet.

The exit code is 0, also if some items have no output. It is 2 if there is nothing to copy, if a folder is there already, or if there is no such version or its files are gone.

## `minicomb api [NAME]`

Looks up what a pipeline can use. Without a name, it lists every public call by subject. With a name, it shows what the call takes and what it does, in the version that you have installed. [The API reference](../api/README.md) has the same as pages.

`NAME` is what you write in a pipeline, such as `ws.copy`, `agent.work` or `Rubric`. Its last part is enough, as in `copy`. If that fits several, you get a list of them, as for the name of a module, such as `components`. The exit code is 0, or 2 if there is no such name.

## `minicomb providers [add NAME]`

Shows the [providers](../setup/providers/README.md) that every run on this machine can use, and where their keys are. With `add NAME`, it registers one. It asks for the key and does not show it. In a script, write the key to its standard input. For a provider that is already there, only the key changes.

| Option | What it does |
| --- | --- |
| `--url URL` | The address of an OpenAI-compatible API. A [proxy](../setup/providers/proxy.md) needs one. |
| `--region REGION` | The AWS region, for `bedrock`. |
| `--use KIND` | [The kind](../setup/providers/README.md), such as `vercel`, when the name does not say it, as for a second account. |

The exit code is 0, or 2 for a mistake. Then nothing is written.

## The page of a run

`run`, `resume` and `show` all show it. While the run goes on, the page keeps up with it:

```text
brave-silver-otter   field_guide
5 of 12 done   14:05   $3.91
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━─────────────────────────

  running             input      step     agent     attempt   time
⠋ calm-red-heron      heron/     draft    writer        2/3   4:10
⠋ brave-old-kestrel   kestrel/   photos   painter       1/3   2:37
↻ shy-blue-osprey     osprey/    draft    writer        1/3   9:42   retry 1: endpoint overloaded

Stopped
✗ happy-sea-otter   otter/   honest
! tiny-loud-wren    wren/    KeyError: 'habitat' (guide.py:31, in photos)

✓ 5 done   ✗ 1 rejected   ! 1 failed   ▸ 3 running   · 2 waiting   ↻ 1 retrying
```

- **A running item** has the step, the agent and the attempt that it is at. `draft#2` is the second call of the step `draft`. The first sandbox can take a minute to start, because its image is built. To see what the agent does, [follow the item](#minicomb-show-name-attempt).
- **`quiet`** beside an item means that [nothing has happened in it for five minutes](../glossary.md#quiet). Its agent may think for a long time, or wait for a command that never ends.
- **An item that stopped** says why in a few words. `honest` is a criterion of a [rubric](../write/pipelines.md#rubrics) that lacked points, or a check that found something.
- **The totals** on top are added up from the items. The time counts while any of them ran. `1 machine lost` says how often an item [started again](record.md#when-a-machine-is-lost) on another one, and `1 item not saved` that its last save failed.
- **A cost** such as `≈$0.30` is [an estimate](../setup/providers/README.md#what-it-costs), at least in part. `$0.30+` may be higher, because the cost of a part is not known, and the page names the models if it can. `$ ?` means that none is known.

When the run has ended, the items are grouped by how they did. Each has its time and cost, and those that stopped say why. A group of more than 20 has no row for each item. Those that stopped are counted by reason, with their names and inputs, and those that are done have the median and the most of their time and cost.

## A run as a graph

With `--graph`, `show` draws the run by [stage](../glossary.md#stage): where its items are, where they stop, and what takes the time and the money.

```text
brave-silver-otter   field_guide
5 of 12 done   14:04   $3.78

╭────────────────────╮   ╭────────────────────╮   ╭────────────────────╮   ╭────────────────────╮
│ watcher            │   │ writer             │   │ critic             │   │ painter            │
│ in look            │   │ in draft           │   │ in review          │   │ in photos          │
│ ━━━━━━━━━━━━━━━─── │   │ ━━━━━━━━━━━━━━━─── │   │ ━━━━━━━━━━──────── │   │ ━━━━━━━━━━──────── │
│ ✓ 10 done          │   │ ✓ 7 done           │   │ ✓ 7 done           │   │ ✓ 5 done           │
│ median 1:44        │   │ ✗ 1 rejected       │   │ median 0:39        │   │ ! 1 failed         │
│ $0.90              │──▶│ ▸ 2 running        │──▶│ $0.18              │──▶│ ▸ 1 running        │
│                    │   │ ↻ 1 retrying       │   │ ↺ 2 back to writer │   │ median 2:29        │
│                    │   │ median 3:19        │   │                    │   │ $0.45              │
│                    │   │ $2.25              │   │                    │   │ ↺ 1/8 sent back    │
│                    │   │ ↺ 6/18 sent back   │   │                    │   │ honest 1           │
│                    │   │ honest 5, has_tit… │   │                    │   │                    │
╰────────────────────╯   ╰────────────────────╯   ╰────────────────────╯   ╰────────────────────╯
                                    ▲                        │
                                    │                        │
                                    ╰────────────────────────╯
```

- **A card is a stage:** who works in which step. The thick part of its bar is the items that have got there. An item that has gone on is `done` here, whatever became of it later.
- **The time** is the median of what an item spends here, over all its attempts. **The cost** is that of all items, with the judges.
- **`↺ 6/18 sent back`** says that the checks sent 6 of 18 attempts back to the agent. The next line names those checks.
- **`↺ 2 back to writer`** says that an item went from here to an earlier stage two times, usually for one more [round](../glossary.md#round).

A stage appears when the first item gets there. Stages that run at the same time stand above each other.

## The page of an item

```text
✗ happy-sea-otter   rejected   12:40   $0.88

  reason         writer left problems after attempt 3 of 3
  run            brave-silver-otter
  input          otter/
  files          records/runs/brave-silver-otter/happy-sea-otter/workspace/
  last attempt   records/runs/brave-silver-otter/happy-sea-otter/last-attempt/

resize_photos
  ✓      code         0:12
         command                     ~ photos/1.jpg, photos/2.jpg and 1 more   5d0c7aa

look
  ✓  1   watcher      1:58   $0.11   + photos.json                             c81f3e2

draft
  ✗  2   writer 1/3   3:20   $0.31   + page.md                                 0a77b3d
         clear 3 of 5   honest 2 of 5
  ✗  3   writer 2/3   2:50   $0.22   ~ page.md                                 e2f9c14
         honest 2 of 5
  ✗  4   writer 3/3   4:20   $0.24   ~ page.md                                 b6d0852
         honest 2 of 5

One attempt:  minicomb show happy-sea-otter 4
```

Below the facts is what happened, step by step, also under earlier commands. `round 2` beside a step says that the item came back to it, and `started again` that another command went on with it.

A row with a number is an attempt of a loop, or outside a loop a reply, a `verify`, a `solve`, a [service](../write/services.md), or all that a [decider](../write/deciders.md) answered in a step. The numbers go through the whole item, and `minicomb show ITEM ATTEMPT` takes them. `writer 1/3` is the first of three attempts, and one that passed at once has no such number. A step in which nothing of this happened has a row without a number, `code`. Time and cost include the judges.

At the end of a row is what it added (`+`), changed (`~`) and deleted (`-`), and the [version](../glossary.md#version) that it made of the item's files. What a check or a command wrote, or the step's own code after its first version, has a row below without a mark. Below a row that did not pass is what its checks found.

The facts on top say why it was rejected or failed, what the pipeline returned, and where the [folders](record.md) of the item are. `put back` names files that a step changed although its `writes` does not cover them.

## The page of an attempt

`show` with the number of a row begins with what its checks found, and then shows what each agent did, and how long after the start of its reply:

```text
✗ happy-sea-otter   attempt 3 of 3 in draft   4:20   $0.24

  check       points   needs
✓ has_title
✗ honest      2 of 5       4
✓ clear       4 of 5

honest  2 of 5
  The page says that the otter sleeps in the water, but no photo shows that.
  Say it as a guess, or leave it out.

  quoted   page.md: "At night it sleeps on its back in the river."
  scale    It says nothing that the photos do not show.

clear  4 of 5
  Short sentences, and each new word is explained.

writer   claude-haiku-5.5   3:50
  0:04   read   photos/3.jpg
  1:12   edit   page.md
  3:41   I took out the claim about the winter, and I say now where each photo was
         taken.

editor   claude-haiku-5.5   0:28

  version    b6d0852   ~ page.md
  messages   records/runs/brave-silver-otter/happy-sea-otter/calls/0003-writer.work/messages.json
  sessions   records/runs/brave-silver-otter/happy-sea-otter/calls/0003-writer.work/sessions/
```

`messages` has what minicomb told each agent, and what that replied. `sessions` has the whole session, with what every command printed, if the [harness](../setup/harnesses/README.md) keeps it. `service` is the folder with what a service wrote, such as [Harbor](../write/harbor.md#looking-into-trials) for a `solve`.

## As JSON

`show --json` prints one object with all that the page says and more, such as the tokens, and cuts no text. Its fields can change with any release. The classes linked here explain most of them:

| Command | What it prints |
| --- | --- |
| `show`, or `show` with a run | [A run](../../src/minicomb/engine/record/events.py) with its `items` and [`stages`](../../src/minicomb/engine/record/stages.py). `run` is its name. `phase` is `live`, `ended`, or `died` if its process did. `started_at` is when its first item began. `counts` has the number of items by status, and `sandboxes_left` names those that no run could stop. A stage also has `median_seconds`, `attempts`, and `sent_back_by` with how often each check did that. |
| `show ITEM` | [An item](../../src/minicomb/engine/record/events.py), with its `history` of [rows](../../src/minicomb/engine/record/parts.py), the `versions` of its files, and what was `spent_by` each agent or service. `input` is what it started from, with the paths that you gave. `folders` has the paths in the record, `returned` what the pipeline gave back, and `put_back` the files that a step changed outside its `writes`. |
| `show ITEM ATTEMPT` | A row, with what each agent `did` in its `replies`, the `results` of the checks, and the paths that are `kept`. |

A cost comes with `some_cost_unknown`, which says that it may be higher, and `some_cost_estimated`. `seconds` counts all runs of the record. A [problem](../../src/minicomb/engine/record/shortfall.py) says `why`, and for a rubric also the `criterion` and its `points`. This prints each rejected item with the criteria that lack points:

```sh
minicomb show --json | jq -r '.items[] | select(.status == "rejected") | [.id, .problems[].criterion] | @tsv'
```

## When the output is not a terminal

`run`, `resume` and `show --follow` print the name of the run, and then one plain line for each change of an item, each retry, and each item that goes quiet. Each line begins with how long the run has taken. The whole page follows at the end.

```text
run brave-silver-otter
   4:12  calm-red-heron   running   writer in draft, attempt 2/3  problems: clear
   9:20  calm-red-heron   running   writer in draft, attempt 2/3  quiet for 5:04  → bash: npm test
  12:50  happy-sea-otter  rejected  12:40  $0.88  7/12 ended  writer left problems after attempt 3 of 3  problems: honest
```

With an item, `show --follow` and `resume` leave the name out, and also print a line for each tool that an agent uses, and one for each new version of its files.
