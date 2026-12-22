# Command line

For anyone running a pipeline. The command line is the only public way to start and follow a run.

## `minicomb run PIPELINE [ITEMS] --out RECORD`

Runs a pipeline for each folder in `ITEMS`. `PIPELINE` is `file.py:name` or `package.module:name`. Without `ITEMS`, it runs once with an empty workspace.

| Option | What it does |
| --- | --- |
| `--settings FILE` | Use this settings file. |
| `--set KEY=VALUE` | Override a setting. |
| `--at-once N` | Run this many items at the same time. |
| `--only ID` | Run only this item. It can be repeated. |
| `--again STATUS` | Also run items that ended `rejected`. `failed` items always run again. |
| `--redo STEP` | Do not reuse this step's saved calls, and run again each item that called it. It can be repeated. |
| `--dry` | Check the pipeline, settings, items and keys, print them, and start nothing. It needs no `--out`. |

Running the same command again resumes the run. Ctrl-C stops the sandboxes and keeps the record, so it is safe.

The exit code is 0 when every item is done, 1 when one is not, and 2 for a mistake in the command or settings. With `--only`, just the items it names count.

## `minicomb watch RECORD`

Shows the same display as `run`, from another terminal, until the run ends. Its exit code is that of the run, or 2 if there is no such record.

## `minicomb show RECORD [ITEM]`

Shows how a run went. With an item, shows its steps, the problems that stopped it, the value it returned and where its files are. The exit code is 0, or 2 if there is no such record or item.

## The display

```text
field_guide   12 items                                   1.2M tokens     14:05     $3.41
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━─────────────────────────────────  7 / 12
✓ 5 done   ✗ 1 rejected   ! 1 failed   ▸ 3 running   · 2 waiting            ↻ 1 retrying

⠹ heron     draft                                        attempt 2/3      4:10     $0.31
  I'll rewrite the opening so that it names the habitat
⠹ kestrel   photos                                       attempt 1/3      2:37     $0.12
  → Bash: ls images/
↻ osprey    revise                                       attempt 1/3      9:42     $0.88
  retry 1: endpoint overloaded

✗ otter     rejected   still too vague after three rounds
! wren      failed     KeyError: 'habitat'
```

It always shows, for the run, the number of items with each status, the time, the tokens and the cost. For each running item it shows its innermost step, its attempt, its time and its cost. A cost such as `$0.30+` may be higher, because the cost of a part was not reported, and `cost unknown` means that none was reported. Below that is what it is doing: the end of what the agent is writing, the last tool it used, a problem that the last checks found, or the error being retried. It lists why each item was rejected or failed.

A narrow terminal leaves out the cost of each item. When not everything fits on the screen, the text moves into the item's row, or is left out, and the last lines say how many items are not shown. When the run ends or you stop it, a summary stays, with the whole ID of every rejected and failed item.

Control characters in what an agent writes are left out, so it cannot change your terminal.

When the output is not a terminal, `run` prints one plain line for each change of an item's status, step or attempt, and for each retry. The same summary follows at the end.
