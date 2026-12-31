# Under the hood

For anyone who writes a pipeline and wants it to run well. In less than ten minutes, it says what happens while a pipeline runs, and what that means for how you write one. To learn the calls themselves, start with [Pipelines](pipelines.md).

This small pipeline is the example on the whole page:

```python
@step(writes="report/", input="./")
async def report(ws):
    await ws.run("python3 clean.py raw.csv clean.csv", writes="clean.csv")
    await gather(chapter(ws, "prices"), chapter(ws, "weather"))
    await editor.work(ws, "Make the chapters in report/ read as one.", writes="report/", until=[consistent])


async def chapter(ws, topic):
    ask = f"Write report/{topic}.md about the {topic} in clean.csv."
    await writer.work(ws, ask, sees="clean.csv", writes=f"report/{topic}.md", until=[figures_match, clear])
```

## Where things are

![Your computer runs the pipeline, the item's machine holds the files and the agents, and a save is a copy at the provider](images/three-places.svg)

Your Python code runs on your computer: the steps, and the checks that you write. Agents and commands work in a sandbox at Modal or Sail, which we call the item's **machine**. Each item has one, for all its agents. The files stay there, and only their names, sizes and hashes come to your computer. What is in a file comes when your code reads it. Only [Harbor's trials](harbor.md) and [`open_sandbox`](pipelines.md#running-commands) use sandboxes of their own, and a [service](services.md) works wherever its author wants. ([With Docker](#with-docker), all of this is on your computer.)

**So for you:**

- Let `ws.run` do what is heavy, as with `clean.py` above. It works where the files are. `ws.read` and `ws.fetch` bring them to your computer first.
- One computer can look after many items, because it mostly waits.
- All agents of an item share its CPUs and memory. If twenty work at once, give `[sandbox.default]` [more of both](settings.md).

## What happens in an attempt

![An agent gets a view of the folder. What it writes becomes a version, the checks read that version, and when they pass, the folder has the changes](images/one-attempt.svg)

No agent works in the item's folder itself. Each gets a **view**: the folder as it is at that moment, with only the files that the agent `sees` or may write, and the evidence of its checks. It can change anything there, and nobody else notices.

When the agent stops, minicomb keeps what its `writes` covers. The folder with these changes is a new **version**. The checks look at exactly this version, and what they find is the agent's next message. When they pass, the changes reach the folder, all at once. If the attempts run out, none of them do.

Making a version copies no file that is still the same. In one of our runs, an item had 215 versions. As full copies they would have been 747 MB, and they took 3.2 MB.

**So for you:**

- **Work in parallel, and divide it by files.** The two writers start from the same folder, and neither sees the other's chapter. If both could write one file, the second call would raise an error before it costs anything.
- **What needs the result of another call comes after it.** The editor finds both chapters, because `gather` has ended.
- **Try things several times.** A [fork](pipelines.md#versions-and-forks) or an older version costs almost nothing, also with a large folder.
- **Hide what an agent should not know with `sees`,** and not with a sentence in the prompt. The agent cannot find even the name of a hidden file.

## What an agent remembers

Each call of `work` begins a new [session](glossary.md#session), and all its attempts share it.

| | The agent's messages | Its files | What it installed, and `/tmp` | Programs it left running |
| --- | --- | --- | --- | --- |
| In the next attempt | Kept | Kept | Kept | Ended |
| In the next call of `work` | Gone | What it wrote in the folder | Gone | Ended |

So the writer of the prices, when it is sent back, still knows what it tried. The editor knows nothing of the writers' thoughts, even if it is the same agent. A judge begins anew each time that it scores, and does not know what it said before.

**So for you:**

- **What one call has to tell the next goes into a file,** such as `notes.md`, or into the prompt.
- **Put programs that agents need into the [image](settings.md).** Otherwise each call installs them again, and checks and `ws.run` never find them.
- For a conversation over several steps of your own, open [a session](pipelines.md#sessions) yourself.

## What survives a crash

When a call has finished, the record has its result. If the run stops, `minicomb resume` goes on: your steps run again from the top, and each call that had finished gives its saved result at once, without paying again. At Modal and Sail, that needs the files of the call, from the record or from [a save](#saves).

| What was going on | When the run goes on |
| --- | --- |
| A `work`, `verify`, `solve` or [service](services.md) that had finished, or a `ws.run` that had succeeded | It is reused. |
| A loop, after some attempts | It goes on with the files of the last one. |
| An agent in the middle of a reply | With Modal and Sail, it [goes on in its session](record.md#sessions-that-go-on) as the last save has it. With Docker, a new session makes that reply again. |
| A service at work | It starts anew, or [goes on](services.md#when-it-is-interrupted) if it can. A `solve` runs only the trials that are missing. |
| Your own code in a step | It runs again. |

### Saves

At Modal and Sail, the files are on the item's machine, and the machine can get lost. Therefore its provider keeps a **save**, a copy that minicomb renews in the background, usually seconds after a new version. While an agent works, it also asks for one about every five minutes. If the machine is lost, the item starts again on a new one by itself. If you start the run again, each item goes on from its save too. A finished call is made and paid for again if files that it needs are neither in the record nor in the last save: they were newer, saving failed, or the save is older than 30 days. If three starts in a row get no further, the item fails.

We once ended a machine on purpose while 20 agents worked on it. Eight had finished and were saved. The other twelve worked again a few seconds later, and $0.90 of the item's $3.50 was paid twice.

**So for you:**

- **Prefer several short calls to one long one.** An agent that works for an hour in one attempt can lose an hour. Three calls with checks between them lose less, and the checks find a mistake sooner.
- **Let your own code do the same each time.** The time, a random number or a download makes the files differ, and then every later call that sees them is made again. Put such code into [a step of its own](record.md#what-it-cannot-see), whose result is saved.
- **Say what a call and its checks see.** A saved call counts as long as none of these files has changed. The writers see only `clean.csv`. If their checks say what they see too, as in `@check(sees=["clean.csv", "report/"])`, a change in any other file does not make their work again.
- **A new prompt, check or model is a new call,** and so is what depends on its files. Put what you still try out late in the pipeline.

[Resuming](record.md#resuming) has the exact rules.

## What comes to your computer

When the item is done, the files that the pipeline's own step `writes` are copied to the item's `output/` in the record, here `report/` and not `clean.csv`. They are ordinary files. A link that an agent made stays one only if it leads to another of these files.

To pass on single folders, deliver them by a pattern with `*` and a slash at its end, such as `writes="tasks/*/"`. Then each folder that it matches stands alone, also one inside another. A link stays as it is if it works within its folder, because installed programs need them. A link to a file or folder outside becomes a copy, and a second link to the same folder another one. In a copy, a link back to the copied folder leads to the copy, so a circle of links ends. Without such a pattern, as with `writes=["one/", "two/"]`, a link from one folder to the other stays a link.

A copy of a folder goes without what a pattern with `!` leaves out. A link right to such a file or folder does bring it, so with `!input/` a folder still gets the one file of `input/` that it links to.

A link out of the workspace is left out, and so is one to the whole workspace from a folder that stands alone. An item fails if links add more than 200,000 files to one such folder, or more than 64 copies of folders in each other, because folders full of links to each other could fill your disk.

The record also has a list of the files of every version. The provider keeps the last save for 30 days. `minicomb fetch` gets the versions still available. For `agent.work`, the record can also have the thoughts and commands of the latest session, as the harness reports them.

**So for you:** name in the pipeline's `writes` only what you want to pass on. Large files in between may stay in the folder, and never travel.

## With Docker

The pipeline does not change, only the places do: each agent and each command has a container of its own with a copy of the files, and all versions are in the record on your disk. So minicomb needs no save there. But a very large folder takes time to copy, and all containers share your computer's memory.

## Before you start a large run

1. Could two parts work at the same time? Give each files of its own.
2. Does each agent see what it needs, and nothing that gives the answer away?
3. Is what the next call has to know in a file or in its prompt?
4. If it stops now, what is the most that you would pay for again?
5. Does the image have the programs, and is the machine large enough for all agents of an item?
6. Does the pipeline's `writes` name what you want to have, and nothing else?
