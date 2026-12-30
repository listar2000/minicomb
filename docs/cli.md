# Command line

For anyone running a pipeline. The command line is the only public way to start and follow a run. `--help` after a command shows what it takes, and `minicomb --version` the version.

## `minicomb run PIPELINE [ITEMS] --out RECORD`

Runs a pipeline for each folder in `ITEMS`, except hidden ones such as `.git`. It ignores plain files beside them. `PIPELINE` is `file.py:name` or `package.module:name`. Without `ITEMS`, it runs once with an empty workspace.

| Option | What it does |
| --- | --- |
| `--settings FILE` | Use this settings file. |
| `--set KEY=VALUE` | Override a [setting](settings.md). It can be repeated. |
| `--at-once N` | Run this many items at the same time. |
| `--only ID` | Run only this item. It can be repeated. |
| `--again rejected` | Also run items that ended `rejected`. `failed` items always run again. |
| `--redo STEP` | Do not reuse this step's saved calls, and run again each item that called it. An item that was done has no results until it is done again. It can be repeated. |
| `--dry` | Load the pipeline and the settings, see that there are items and that [the settings can work](settings.md#what-is-checked-before-a-run-starts), print them, and start nothing. With `--out`, it also says which items would run in that record. |

Before a run starts, and with `--dry`, a `note:` points out what is probably a mistake: a name in the settings that is much like one in the pipeline, an agent, LLM or sandbox that the settings do not have, or a model of an agent that its service does not list. It knows the agents and LLMs whose names are written in the pipeline's own file. The run starts anyway.

Running the same command again resumes the run. It says first how many items run and how many stay as they are, and which results `--redo` takes away:

```text
This run goes on with 3 items. 5 done and 1 rejected stay as they are.
Done before, and without results until done again: heron.
```

A record of a run with `ITEMS` needs them each time, so that a command that forgets them does not add an item called `item`.

An item that ended does not run again because its folder changed. The run says so then, and ends with the command that runs it again. The same goes for `--dry`. The page at the end shows all items of the record, also those that had ended before, and what this run took and cost by itself.

A run can also end before all items have started, when three in a row [fail for the same reason](providers/README.md#when-a-provider-stops-answering). It says why, and the same command goes on with the rest.

Ctrl-C stops the sandboxes and keeps the record, so it is safe. Pressing it again does not skip that, because a sandbox left behind costs money. `kill` and closing the terminal do the same as Ctrl-C. To let a run outlive its terminal, start it with `nohup`.

Two things do not stop at the first Ctrl-C. When the pipeline's own code blocks the event loop, press it again after a second to interrupt that code. When code in a thread is still running, such as a check that hangs, minicomb cannot stop it: `run` tells you two seconds after the run has ended, and another Ctrl-C ends it.

The exit code is 0 when every item is done, 1 when one is not, and 2 for a mistake in the command or settings. With `--only`, just the items it names count. A run that you stop gives 1.

If the pipeline's file has a bug, `run` shows the line that broke. A bug that only shows while an item runs fails that item, and its reason names the line.

## `minicomb watch RECORD [ITEM | --graph]`

Follows a run from another terminal until it ends, with the same [page](#the-page-of-a-run) as `run`. With an item, it follows only that one, on [its own page](#the-page-of-an-item), which also shows what its agent does. With `--graph`, it draws [the stages of the pipeline](#a-run-as-a-graph) instead of the items. The exit code is that of the run or the item, or 2 if there is no such record or item. Ctrl-C stops the watching, not the run, and then a line says how to follow it again.

If the process of the run died before it could end the record, `watch` and `show` say so.

## `minicomb show RECORD [ITEM [ATTEMPT] | --graph] [--json]`

Shows the [page of a run](#the-page-of-a-run), also [as a graph](#a-run-as-a-graph), the [page of an item](#the-page-of-an-item), or all that happened in [one attempt](#the-page-of-an-attempt). It also works while the run goes on. With `--json`, it prints the same [as JSON](#as-json). The exit code is 0, or 2 if there is no such record, item or attempt.

## `minicomb fetch RECORD ITEM VERSION --to FOLDER`

Puts the files of one [version](glossary.md#version) of an item into a new or empty folder. The [page of the item](#the-page-of-an-item) lists all versions, also those of attempts that the checks turned down. `VERSION` is the ID there, or as much of it as no other version has.

[Where the files are](record.md#where-the-files-are) depends on the sandbox provider. With Docker, all versions are in the record, and `fetch` copies them from there. With Modal and Sail, they are in a [save](glossary.md#save) at the provider. Then `fetch` starts a sandbox from the last save, brings the files here and stops the sandbox, which needs the key of the provider and usually takes a few seconds. Ctrl-C stops it too, and one that is left behind ends after an hour. A provider keeps a save for 30 days. After that, and for a version that was lost with its machine, `fetch` says that the files are gone.

The exit code is 0, or 2 if there is no such version or its files are gone. It works while the run goes on, but a version that was made a moment ago may not be in a save yet.

## `minicomb providers [add NAME]`

Shows the [providers](providers/README.md) that every run on this machine can use, and where their keys are, as a run in the current folder would find them.

With `add NAME`, it registers a provider under that name. It asks for the key and does not show it. In a script, write the key to its standard input. A provider that is already there gets another key, and nothing else changes.

| Option | What it does |
| --- | --- |
| `--url URL` | The address of an OpenAI-compatible API. A [proxy](providers/proxy.md) needs one. |
| `--region REGION` | The AWS region, for `bedrock`. |
| `--use KIND` | `vercel`, `bedrock` or `proxy`, when the name does not say it, such as for a second account. |

The exit code is 0, or 2 for a mistake. Then nothing is written.

## The page of a run

`run`, `watch` and `show` all show a run in the same way. While it goes on, the page keeps up with it:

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

- **A running item** says who works on it, in which step and in which attempt. If several work at once, it names one of them: the last that is being retried, or else the last that started or had a trial end. Beside that, or below it, is what the last checks found. The last line says what is done just now: the end of what the agent is writing, the last tool it used, that the checks or the pipeline's own code are running, how many trials of a `solve` have ended, or the error being retried.
- **An item that was rejected or failed** says why. Three or more that ended with the same words share a row.
- **An item that is done** has a row while there is room on the screen for all of them.
- **The totals** are at the bottom. Like the time and cost of each item, they count all runs of the record, and `this run 0:05 $0.02` is the part of the last one, if there were others.

When there are too many items for the screen, each gets fewer lines. If it has only one, it shows what the last checks found or what is done just now. If that is still too much, a line says how many are not shown. Those that may need a look then come first: the [quiet](glossary.md#quiet) ones, and the ones being retried. Below the page is the command that follows one item.

When the run ends or you stop it, the page has a row for every item: with what the pipeline returned if it is done, and with where it was if it was cut off. Items that the run did not get to have a row too, and three or more of them share one. What was found in a rejected item gets more room:

```text
✓ coot      done        6:01    $0.22   words: 412, photos: 3

✗ otter     rejected   12:40    $0.88   writer left problems after attempt 3 of 3
    honest 2/5   The page says that the otter sleeps in the water, but no photo shows that.
                 Say it as a guess, or leave it out.
```

`honest 2/5` is a criterion of a [rubric](pipelines.md) and its points, and the judge's reason follows. A criterion that has the points it needs is left out, because it does not stop the item. When only the points in all are too few, a line says how many the rubric needs. Below the totals are the commands that you may want next. You can copy them as they stand, from the folder you are in, also one that goes on in the next line. Above them is when the last run started, and which models have worked in the record.

A cost such as `≈$0.30` is [an estimate](providers/README.md#what-it-costs), at least in part. `$0.30+` may be higher, because the cost of a part is not known, and `$ ?` means that none is known. Then the totals say which model has no public price, if that is why. The [harness](harnesses/README.md) decides whether tokens and cost grow with each request to the model, or come when a turn ends.

In a terminal, a text that does not fit ends in `…`, and the page of the item has all of it. When the run has ended, no item, ID, path or command is left out or cut.

An item is quiet when nothing has happened in it for five minutes. `◷ 2 quiet` counts them, and each says for how long, also on its own page. Its agent may wait for a command that never ends or think for a long time, or a check or a single trial may be slow, so look at what it did last. An item that waits for several trials of a `solve` is not called quiet, because trials take long.

Control characters in what an agent writes are left out, so it cannot change your terminal.

## A run as a graph

`watch` and `show` with `--graph` show the same run by [stage](glossary.md#stage): where its items are, where they stop, and what takes the time and the money.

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

- **A card is a stage:** who works in which step. A step without an agent has one too, and so has a `verify` on its own.
- **The bar is all items of the run.** Its thick part has those that are at work here, ended here, or have gone on. An item that has gone on is `done` here, whatever became of it later. One that was sent back does not count here while it is at a stage that leads here again, and neither does one whose work here was cancelled. If an item is at several stages at once, only the totals say that it retries or is quiet.
- **The time** is the median of what an item spends here, over all its attempts. An item that is still here counts only if all are. **The cost** is that of all items, and includes the judges.
- **`↺ 6/18 sent back`** counts the attempts of the loops here: the checks sent 6 of 18 back to the agent, and it tried again. The next line names those checks, and how often each did it.
- **`↺ 2 back to writer`** says that an item went from here to an earlier stage two times, which is usually one more [round](glossary.md#round). A yellow arrow shows the way. If an item ran several times, because a run was resumed or with `--redo`, the number is that of the run in which it went back most often.

Where the stages do not fit beside each other, the graph goes on below, from right to left. In a low terminal, each card says less.

A pipeline is ordinary Python and does not say what its stages are, so the graph shows what the items did. A stage appears when the first item gets there, and an arrow when the first item has gone that way. Stages that run at the same time stand above each other. All attempts and [repeated calls](pipelines.md#steps) of a step are one stage.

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
Try it again:
  minicomb run guide.py:field_guide items/ --out runs/june --again rejected --only otter
```

The table has a row for each attempt of a loop, over all runs of the record, with what its checks found, beside it or below it. Its time and cost include those of the judges. Outside a loop, a row is a turn of an agent or an LLM, a `verify`, or a `solve` with how many trials passed. A step that did none of this has a row without a number, unless it only found again what an earlier run had saved.

A row that did not come to its own end says why, such as `failed: the service is down`. Checks run in their order until one fails, so a row may also name those that did not run.

The second table is the item's history: a line for each [version](glossary.md#version) of its files, with who or what made it, and the first names of the files that were added (`+`), changed (`~`) and deleted (`-`). `its own code` is that of the step. A check has a line if it left something for the agent to read. When calls work side by side, each has lines of its own. The first to finish becomes the workspace, and for each of the others, a line such as `painter lands` says when its files came on top. `follows` names the version that a line starts from, if that is not the one above it. [`fetch`](#minicomb-fetch-record-item-version---to-folder) brings the files of any of them here.

Below that is what the last checks found. When that does not fit on the screen, each problem gets only a few lines, without what was asked for and what the judge quotes, and the page of the attempt has all of it. `files` are those after the last step that finished. For an item that is done, `results` holds only the ones that the pipeline [`writes`](pipelines.md#what-a-call-sees-and-writes), and `returned` is what it returned. When a loop was rejected, `last attempt` holds the files that its checks turned down. `calls` has what the agents were told and what they did. If a step changed files that its `writes` does not cover, `put back` names them.

## The page of an attempt

`show` with the number in front of a row shows what each agent did there, one after the other, with its model: every tool it used and all that it wrote, and how long after the start of its turn. Then come the checks, and what they found:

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
messages   runs/june/items/otter/calls/0003-writer.work/chat.json
sessions   runs/june/items/otter/calls/0003-writer.work/sessions/

Get its files:
  minicomb fetch runs/june otter b6d0852 --to otter-b6d0852
```

Below what an agent did are the files that its turn added, changed and deleted, and those that were put back or not kept because its `writes` does not cover them. The last command brings all files here as they were after this attempt. Once the loop has ended, `messages` has what minicomb told each agent, and what that replied. `sessions` has the whole chat with each agent, with what every command printed, if the [harness](harnesses/README.md) keeps it. For a `solve`, `trials` is the folder with [what the trial runner wrote](harbor.md#looking-into-trials).

## As JSON

`show --json` is for scripts, and for agents that run minicomb. It prints one object with all that the page says, and it cuts no text to fit a screen. These are the fields:

| Of | Fields |
| --- | --- |
| a run | `record`, `pipeline`, `status` (`running`, `ended`, `stopped` or `died`), `counts` of items by status, `items`, `models` with the agents that worked with each, `without_price` with the models that have no public price, `no_more` with the reason if no more items started because several in a row [failed for it](providers/README.md#when-a-provider-stops-answering), `last_run` with its own `seconds`, `tokens` and cost if there were others, `changed` with the items that ended before that and had another folder when it began, `resume`, the command that goes on with it, if items wait or failed, and `sandboxes_left` with those that an earlier run could not stop, each with its `item`, its `id` and the provider that it `use`s |
| a stage, in `stages` of the run | `step`, `agent`, `items` that came there with the `status` that each has there, `median_seconds`, `attempts`, how many were `sent_back`, `sent_back_by` each check, `then` with the stages to which so many `items` went on, and `back` with those to which an item was sent back so many `times` |
| an item | `id`, `status` (`waiting`, `running`, `done`, `rejected` or `failed`), `reason`, `problems`, `checks` with what the last ones found and `attempts_used`, both over all its loops and runs, `returned`, `machines_lost` with how often it started again because its sandbox was gone, and its [folders](record.md), as far as they are there: `results`, `files` with what its pipeline had when it was rejected or failed, `last_attempt` and `calls` |
| an item that runs, or was cut off | `at`: its `step`, `agent`, `attempt` and `attempts`, and `checking` |
| an item that runs | `doing`, the last line that its agent wrote or the last tool it used, `retrying` (the error), `trials` of a `solve` with how many have `ended`, and `quiet_seconds`, for which nothing has happened in it, if it does not wait for trials |
| `show RECORD ITEM` | those of the item, `spent_by` each agent, `history`, with the rows of its page, `versions` of its files, and `put_back` with the files that a `step` changed and that did not leave it, because its `writes` does not cover them |
| a row | `number`, `run`, `step`, `agent`, `attempt`, `attempts`, `status`, the `error` that ended it, `problems`, `checks`, and for a `solve` its `trials` with how many `passed` and how many are `valid` |
| a version | `id`, `made_at`, `made_by` (`input`, `turn`, `command`, `check`, `code` or `landing`), the `run`, `step`, `agent` and `row` in which that was, the version that it `follows`, for a landing the last version of what `lands`, and `files` |
| `show RECORD ITEM ATTEMPT` | those of the row, `item`, `messages`, `sessions`, `trial_folders`, and `turns`, each with its `agent`, its `model`, its `error`, its `trials`, the `version` that it left, its `files`, and what it `did`: every `text`, `tool` and `retry`, `after` so many seconds |
| the `files` of a turn or a version | those that it `changed`, and which of these it `added` or `deleted`. For a turn, also those that were `put_back`, and those that were `left_out`, because its `writes` does not cover them |
| files, there and in `put_back` | the `count`, and the names of the `first` few |
| a check | `name`, `passed` (`null` if it did not run, because one before it failed), `problems`, and for a rubric `scores`, the points of each criterion, each `out_of` so many, with the `reasons` and a `note`, which also says how many points are needed in all |
| a problem | `found`, and for a criterion of a rubric `criterion`, `points`, `of`, what it `needs`, whether that is `enough`, what it `asks`, and `quotes` |

A run, an item, a row and a turn also have `started_at`, `seconds`, `tokens`, `cost_usd`, `some_cost_unknown`, which says that the cost may be higher, and `some_cost_estimated`, which says that a part of it comes from public prices. A run and an item have `ended_at` too. A stage has the last four of these. `seconds` counts all runs of the record, and the two times are those of the last one. A field without a value is `null`.

This prints each rejected item with the criteria that lack points:

```sh
minicomb show runs/june --json | jq -r '.items[] | select(.status == "rejected") | [.id, .problems[].criterion] | @tsv'
```

## When the output is not a terminal

`run` and `watch` print one plain line for each change of an item's status, step or attempt, for each retry, and each time that more trials of a `solve` have ended. When an item goes [quiet](glossary.md#quiet), a line says so, and again each time that this has lasted twice as long. Each line begins with how long the run has taken. `watch` begins with what is running already.

```text
   4:12  heron    running   writer in draft, attempt 2/3  1 problem: clear 3/5
   9:20  heron    running   writer in draft, attempt 2/3  quiet for 5:04  → bash: npm test
  12:50  otter    rejected  12:40  $0.88  7/12 ended  writer left problems after attempt 3 of 3  1 problem: honest 2/5
```

With an item, `watch` also prints a line for each tool, with the agent that used it, such as `writer → read: photos/3.jpg`, and one for each new [version](glossary.md#version) of its files, with its ID. The page of the run or the item follows at the end. No line is wrapped. On the page of a run, a text ends after 300 characters, and so does a command that an agent ran. The page of an item has every problem in full.
