# Under the hood

What happens while a pipeline runs, and what that means for how you write one. To learn the calls themselves, start with [Pipelines](pipelines.md).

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

Your Python code runs on your computer: the steps, and the checks that you write. Agents and commands work in a sandbox, which we call the item's **machine**. Each item has one, for all its agents. The files stay there, and only their names, sizes and hashes come to your computer. What is in a file comes when your code reads it.

At Modal or Sail, the machine is in the cloud. With Docker, it is a container on your computer, and all items share your computer's memory, processors and disk. Only [Harbor's trials](harbor.md) and [`open_sandbox`](pipelines.md#running-commands) use sandboxes of their own, and a [service](services.md) works wherever its author wants.

**So for you:**

- Let `ws.run` do what is heavy, as with `clean.py` above. It works where the files are. `ws.read` and `ws.fetch` bring them to your computer first.
- One computer can look after many items, because it mostly waits.
- All agents of an item share its CPUs and memory. If twenty work at once, give `[sandbox.default]` [more of both](../run/settings.md).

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

Each call of `work` begins a new [session](../glossary.md#session), and all its attempts share it.

| | The agent's messages | Its files | What it installed, and `/tmp` | Programs it left running |
| --- | --- | --- | --- | --- |
| In the next attempt | Kept | Kept | Kept | Ended |
| In the next call of `work` | Gone | What it wrote in the folder | Gone | Ended |

So the writer of the prices, when it is sent back, still knows what it tried. The editor knows nothing of the writers' thoughts, even if it is the same agent. A judge begins anew each time that it scores, and does not know what it said before.

**So for you:**

- **What one call has to tell the next goes into a file,** such as `notes.md`, or into the prompt.
- **Put programs that agents need into the [image](../run/settings.md).** Otherwise each call installs them again, and checks and `ws.run` never find them.
- For a conversation over several steps of your own, open [a session](pipelines.md#sessions) yourself.

## What survives a crash

When a call has finished, minicomb saves its result, with few exceptions, such as a `solve` with fewer valid trials than you asked for. If the run stops or you [pause](../run/record.md#pausing) it, `minicomb resume` goes on: your steps run again from the top, and each saved call gives its result at once, without paying again.

| What was going on | When the run goes on |
| --- | --- |
| A `work`, `verify`, `solve` or [service](services.md) that was saved, or a `ws.run` that had succeeded | It is reused. |
| A loop, after some attempts | It goes on with the files of the last one. |
| An agent in the middle of a reply | It [goes on in its session](../run/record.md#sessions-that-go-on) as the last save has it. |
| A service at work | It starts anew, or [goes on](services.md#when-it-is-interrupted) if it can. A `solve` runs only the trials that are missing. |
| Your own code in a step | It runs again. |

The files are on the item's machine, and the machine can get lost. So its provider keeps a **save**, a copy that minicomb renews in the background, usually seconds after a new version. If the machine is lost, [the item goes on](../run/record.md#when-a-machine-is-lost) from the save on a new one, by itself. A saved call whose files are neither in the record nor in the save is made and paid for again.

We once ended a machine on purpose while 20 agents worked on it. Eight had finished and were saved. The other twelve worked again a few seconds later, and $0.90 of the item's $3.50 was paid twice.

**So for you:**

- **Prefer several short calls to one long one.** An agent that works for an hour in one attempt can lose an hour. Three calls with checks between them lose less, and the checks find a mistake sooner.
- **Let your own code do the same each time.** The time, a random number or a download makes the files differ, and then every later call that sees them is made again. Put such code into [a step of its own](../run/record.md#what-it-cannot-see), whose result is saved.
- **Say what a call and its checks see.** A saved call counts as long as none of these files has changed. The writers see only `clean.csv`. If their checks say what they see too, as in `@check(sees=["clean.csv", "report/"])`, a change in any other file does not make their work again.
- **A new prompt, check or model is a new call,** and so is what depends on its files. Put what you still try out late in the pipeline.

[Resuming](../run/record.md#resuming) has the exact rules.

## What comes to your computer

When the item is done, the files that the pipeline's own step `writes` are copied to the item's `output/` in the record, here `report/` and not `clean.csv`. So name in the pipeline's `writes` only what you want to pass on. Large files in between may stay in the folder, and never travel.

If a pipeline makes several folders that each have to work alone, such as tasks, deliver them with `writes="tasks/*/"`. What a link in them leads to [comes along](../run/record.md#links-in-the-output).

## Before you start a large run

1. Could two parts work at the same time? Give each files of its own.
2. Does each agent see what it needs, and nothing that gives the answer away?
3. Is what the next call has to know in a file or in its prompt?
4. If it stops now, what is the most that you would pay for again?
5. Does the image have the programs, and is the machine large enough for all agents of an item?
6. Does the pipeline's `writes` name what you want to have, and nothing else?
