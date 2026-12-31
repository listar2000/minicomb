# Command line

For anyone running a pipeline. `--help` after a command shows what it takes. This page says what the commands do beyond that, and how to read what they show.

## `minicomb run PIPELINE [ITEMS] --out RECORD`

Starts a run: a pipeline for each folder in `ITEMS`, except hidden ones such as `.git`. It ignores plain files beside them. `PIPELINE` is `file.py:name` or `package.module:name`. Without `ITEMS`, it runs once with an empty workspace. `RECORD` is a new folder, or an empty one.

| Option | What it does |
| --- | --- |
| `--settings FILE` | Use this settings file. |
| `--set KEY=VALUE` | Override a [setting](settings.md). It can be repeated. |
| `--at-once N` | Run this many items at the same time. |
| `--dry` | Check that [the settings can work](settings.md#what-is-checked-before-a-run-starts), print them and the items, and start nothing. |

A `note:` before the run points out what is probably a mistake, such as a model that its service does not list. The run starts anyway.

**The record gets a copy of every item** before the first one starts. From then on you can change or delete your folders. The record grows by their size, and a run for which the disk is too small doesn't start. In the copy, keys are replaced as [everywhere in a record](record.md#record). A file whose name holds a key can't be kept, so then nothing starts either.

**Ctrl-C is safe.** It stops the sandboxes and keeps the record, as `kill` and closing the terminal do. To let a run outlive its terminal, start it with `nohup`. If your own code hangs, press Ctrl-C again after a second.

A run starts no more items when three in a row [fail for the same reason](providers/README.md#when-a-provider-stops-answering).

The exit code is 0 when every item is done, 1 when one is not or you stopped the run, and 2 for a mistake in the command or settings. An item that another command has taken doesn't count.

## `minicomb resume RECORD [ITEM]`

Goes on with a run, or with one item of it, from the record alone. It takes each item that was stopped or cut off, or that `failed`, and says first how many these are. What it can reuse depends on [what each call uses](record.md#resuming).

| Option | What it does |
| --- | --- |
| `--rejected` | Also take items that ended `rejected`. |
| `--redo STEP` | Make this step again, with all that is inside it, in each item that called it, however that ended. An item that was done has no output until it is done again. It can be repeated. |
| `--set KEY=VALUE` | Override a setting, on top of what `run` was given. It stays so for these items when you resume them again. It can be repeated. |
| `--at-once N` | Work on this many items at the same time. This holds for one command only. |

**The pipeline and the settings are read again,** from the files that `run` used, in the folder where you typed it. So you can repair them first. If one of the files is gone, nothing starts. If that whole folder is gone, because you moved your project, the folder where you are counts. One command uses one folder: after a move, go on from the new one. Code of a pipeline that opens a file by a relative path always looks where you are, so begin such a path with `Path(__file__).parent`.

**Items with different keys don't go on together,** such as when you gave one of them another variable in `pass_env` with `--set`. Minicomb starts nothing then, and names the items that you have to resume by themselves.

**[Several commands](record.md#several-commands-at-the-same-time) can work in one record.** Each leaves alone what another one works on, and says so. If that is all that is left, it starts nothing, and the exit code is 2.

The exit code is 0 when every item that it went on with is done, also if there was none. It is 1 when one is not or you stopped it, and 2 for a mistake. So 0 doesn't say that every item of the run is done: a rejected one stays rejected without `--rejected`, or a `--redo` of a step that it called.

## `minicomb watch RECORD [ITEM | --graph]`

Follows a run from another terminal until no command works on it any more, with the same [page](#the-page-of-a-run) as `run`. With an item, it follows that one and shows what its agent does. With `--graph`, it draws [the stages of the pipeline](#a-run-as-a-graph). Ctrl-C stops the watching, not the run. The exit code is that of the run or the item, or 2 if there is no such record or item.

## `minicomb show RECORD [ITEM [ATTEMPT] | --graph] [--json]`

Shows the [page of a run](#the-page-of-a-run), also [as a graph](#a-run-as-a-graph), the [page of an item](#the-page-of-an-item), or all that happened in [one attempt](#the-page-of-an-attempt). With `--json`, it prints the same [for a script](#as-json). It also works while the run goes on. The exit code is 0, or 2 if there is no such record, item or attempt.

## `minicomb fetch RECORD ITEM VERSION --to FOLDER`

Puts the files of one [version](glossary.md#version) of an item into a new or empty folder. The [page of the item](#the-page-of-an-item) lists the versions, also those that the checks turned down. The beginning of an ID is enough.

With Modal and Sail, `fetch` starts a small sandbox from the item's last [save](glossary.md#save) and stops it again. That usually takes a few seconds, needs the provider's key, and works [for 30 days](record.md#every-version-of-the-files). A version that was made a moment ago may not be in a save yet. The exit code is 0, or 2 if there is no such version or its files are gone.

## `minicomb providers [add NAME]`

Shows the [providers](providers/README.md) that every run on this machine can use, and where their keys are. With `add NAME`, it registers one. It asks for the key and does not show it. In a script, write the key to its standard input. For a provider that is already there, only the key changes.

| Option | What it does |
| --- | --- |
| `--url URL` | The address of an OpenAI-compatible API. A [proxy](providers/proxy.md) needs one. |
| `--region REGION` | The AWS region, for `bedrock`. |
| `--use KIND` | `vercel`, `bedrock` or `proxy`, when the name does not say it, such as for a second account. |

The exit code is 0, or 2 for a mistake. Then nothing is written.

## The page of a run

`run`, `resume`, `watch` and `show` all show it. While the run goes on, the page keeps up with it:

```text
  item      status      time     cost
⠋ heron     running     4:10    $0.31   writer in draft, attempt 2/3     1 problem: clear 3/5
    I'll rewrite the opening so that it names the habitat
⠋ kestrel   running     2:37    $0.12   painter in photos, attempt 1/3
    → Bash: ls images/
↻ osprey    running     9:42    $0.88   writer in draft, attempt 1/3
    retry 1: endpoint overloaded

! wren      failed      0:22    $0.00   KeyError: 'habitat' (guide.py:31, in photos)

✗ otter     rejected   12:40    $0.88   writer left problems after attempt 3 of 3
    honest 2/5   The page says that the otter sleeps in the water, but no photo shows tha…

━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━───────────────────────────────────────
field_guide   7 of 12 items ended   14:05   $3.41   1.0M tokens
✓ 5 done   ✗ 1 rejected   ! 1 failed   ▸ 3 running   · 2 waiting   ↻ 1 retrying
```

- **A running item** says who works on it, in which step and attempt, and what the last checks found. `draft#2` is the second call of the step `draft`. The last line is what happens just now: what the agent writes, the tool it used, or the error being retried. The first sandbox can take a minute to start, because its image is built.
- **`quiet`** beside an item means that [nothing has happened in it for five minutes](glossary.md#quiet). Its agent may think for a long time, or wait for a command that never ends.
- **An item that was rejected or failed** says why. `honest 2/5` is a criterion of a [rubric](pipelines.md#rubrics) and its points, and the judge's reason follows. When the run has ended, there is more room for this.
- **The totals** at the bottom are added up from the items. The time counts while any of them ran. `1 machine lost` says how often an item [started again](record.md#with-modal-and-sail) on another one, and `1 item not saved` that its last save failed.
- **A cost** such as `≈$0.30` is [an estimate](providers/README.md#what-it-costs), at least in part. `$0.30+` may be higher, because the cost of a part is not known, and `$ ?` means that none is known.

With too many items for the screen, those that are quiet or being retried come first. When the run ends, every item has its row, and below the totals are the commands that show more.

## A run as a graph

With `--graph`, `watch` and `show` draw the run by [stage](glossary.md#stage): where its items are, where they stop, and what takes the time and the money.

```text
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

━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━─────────────────────────────────────────
field_guide   7 of 12 items ended   14:04   $3.78   1.2M tokens
✓ 5 done   ✗ 1 rejected   ! 1 failed   ▸ 3 running   · 2 waiting   ↻ 1 retrying
```

- **A card is a stage:** who works in which step. The thick part of its bar is the items that have got there. An item that has gone on is `done` here, whatever became of it later.
- **The time** is the median of what an item spends here, over all its attempts. **The cost** is that of all items, with the judges.
- **`↺ 6/18 sent back`** says that the checks sent 6 of 18 attempts back to the agent. The next line names those checks.
- **`↺ 2 back to writer`** says that an item went from here to an earlier stage two times, usually for one more [round](glossary.md#round).

A stage appears when the first item gets there. Stages that run at the same time stand above each other.

## The page of an item

```text
✗ otter   rejected   12:40   $0.88   210.0k tokens
  writer left problems after attempt 3 of 3

      step            agent     attempt   time    cost
✓     resize_photos                       0:12
✓ 1   look            watcher             1:58   $0.11   Three photos, all by day
✗ 2   draft           writer    1/3       3:20   $0.31   2 problems: clear 3/5, honest 2/5
✗ 3   draft           writer    2/3       2:50   $0.22   1 problem: honest 2/5
✗ 4   draft           writer    3/3       4:20   $0.24   1 problem: honest 2/5

  version   step            made by        files
  91be2f0                   the input      + notes.md, photos/1.jpg, photos/2.jpg, photos/3.jpg
  5d0c7aa   resize_photos   a command      ~ photos/1.jpg, photos/2.jpg, photos/3.jpg
  c81f3e2   look            watcher        + photos.json
  0a77b3d   draft           writer 1/3     + page.md
  e2f9c14   draft           writer 2/3     ~ page.md
  b6d0852   draft           writer 3/3     ~ page.md

honest   2 of 5 points, and it needs 4
  The page says that the otter sleeps in the water, but no photo shows that. Say it as a
  guess, or leave it out.
  asked for: "It says nothing that the photos do not show."
  quotes: page.md: "At night it sleeps on its back in the river."

cost           watcher $0.11   writer $0.70   editor $0.074
files          runs/june/items/otter/workspace/
last attempt   runs/june/items/otter/last-attempt/
calls          runs/june/items/otter/calls/

See all that happened in row 4:
  minicomb show runs/june otter 4
Get the files of a version:
  minicomb fetch runs/june otter b6d0852 --to otter-b6d0852
```

The first table has a row for each attempt of a loop, over all runs of the record, with what its checks found. Outside a loop, a row is a reply, a `verify`, a `solve` or a [service](services.md). A step in which nothing of this happened has no number. Time and cost include the judges.

The second table has the [versions](glossary.md#version) of the item's files: who or what made each one, and what it added (`+`), changed (`~`) and deleted (`-`). A line such as `painter lands` says when the files of a call came on top of what others had finished beside it. A column `follows` appears if a version does not follow the one above it.

Below that is what the last checks found, and where the [folders](record.md) of the item are. `put back` names files that a step changed although its `writes` does not cover them.

## The page of an attempt

`show` with the number of a row shows what each agent did there, and how long after the start of its reply. Then come the checks and what they found:

```text
✗ otter   1 problem   row 4   draft   attempt 3 of 3   4:20   $0.24

writer   anthropic/claude-haiku-5.5   3:50   $0.21   61.0k tokens   2 tool calls
  0:04   → read: photos/3.jpg
  1:12   → edit: page.md
  3:41   I took out the claim about the winter, and I say now where each photo was taken.
  files   ~ page.md

editor   anthropic/claude-haiku-5.5   0:28   $0.030   9.0k tokens

✓ has_title   ✗ quality
quality gives 6 of 10 points. It needs at least 4 for each criterion.

honest   2 of 5 points, and it needs 4
  The page says that the otter sleeps in the water, but no photo shows that. Say it as a
  guess, or leave it out.
  asked for: "It says nothing that the photos do not show."
  quotes: page.md: "At night it sleeps on its back in the river."

clear   4 of 5 points
  Short sentences, and each new word is explained.

started    2026-12-22 10:05:49
messages   runs/june/items/otter/calls/0003-writer.work/messages.json
sessions   runs/june/items/otter/calls/0003-writer.work/sessions/

Get its files:
  minicomb fetch runs/june otter b6d0852 --to otter-b6d0852
```

`messages` has what minicomb told each agent, and what that replied. `sessions` has the whole session, with what every command printed, if the [harness](harnesses/README.md) keeps it. `service` is the folder with what a service wrote, such as [Harbor](harbor.md#looking-into-trials) for a `solve`.

## As JSON

`show --json` prints one object with all that the page says, and cuts no text. Its fields are those of minicomb's own classes, so they can change with any release. The docstrings there explain most of them:

| Command | What it prints |
| --- | --- |
| `show RECORD` | [A run](../src/minicomb/engine/events.py) with its `items` and [`stages`](../src/minicomb/engine/stages.py). `phase` is `live`, `ended`, or `died` if its process did. `started_at` is when its first item began. `counts` has the number of items by status, and `sandboxes_left` names those that no run could stop. A stage also has `median_seconds`, `attempts`, and `sent_back_by` with how often each check did that. |
| `show RECORD ITEM` | [An item](../src/minicomb/engine/events.py), with its `history` of [rows](../src/minicomb/engine/parts.py), the `versions` of its files, and what was `spent_by` each agent. `folders` has the paths, `returned` what the pipeline gave back, and `put_back` the files that a step changed outside its `writes`. |
| `show RECORD ITEM ATTEMPT` | A row, with what each agent `did` in its `replies`, the `results` of the checks, and the paths that are `kept`. |

A cost comes with `some_cost_unknown`, which says that it may be higher, and `some_cost_estimated`. `seconds` counts all runs of the record. A [problem](../src/minicomb/engine/shortfall.py) says `why`, and for a rubric also the `criterion` and its `points`. This prints each rejected item with the criteria that lack points:

```sh
minicomb show runs/june --json | jq -r '.items[] | select(.status == "rejected") | [.id, .problems[].criterion] | @tsv'
```

## When the output is not a terminal

`run`, `resume` and `watch` print one plain line for each change of an item, each retry, and each item that goes quiet. Each line begins with how long the run has taken. The whole page follows at the end.

```text
   4:12  heron    running   writer in draft, attempt 2/3  1 problem: clear 3/5
   9:20  heron    running   writer in draft, attempt 2/3  quiet for 5:04  → bash: npm test
  12:50  otter    rejected  12:40  $0.88  7/12 ended  writer left problems after attempt 3 of 3  1 problem: honest 2/5
```

With an item, `watch` and `resume` also print a line for each tool that an agent uses, and one for each new version of its files.
