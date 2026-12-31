# Write a service

For anyone whose pipeline needs work that is done outside its sandboxes, such as rendering a website, or training a model on machines of its own. A service gets a copy of one folder, works wherever it likes, and returns a result.

If a command in the item's sandbox can do the work, use [`ws.run`](pipelines.md#running-commands). A service is for what needs another place, a key that no agent may see, or more time than you want to lose with a machine.

## An example

This one sends a website to a renderer and returns pictures:

```python
from dataclasses import dataclass

import httpx

from minicomb import Agent, Job, Service, TransientError, Version, step


@dataclass(frozen=True)
class RenderOptions:
    url: str


class Render(Service[RenderOptions]):
    name = "render"
    keys = ("RENDER_KEY",)

    async def run(self, job: Job, *, width: int = 1280) -> Version:
        page = (job.folder / "index.html").read_bytes()
        try:
            async with httpx.AsyncClient(headers={"Authorization": self.env["RENDER_KEY"]}) as client:
                reply = await client.post(self.options.url, params={"width": width}, content=page)
                reply.raise_for_status()
        except httpx.HTTPError as error:
            raise TransientError(f"the renderer failed: {error}") from error
        (job.out / "index.png").write_bytes(reply.content)
        return job.kept


render = Render()


@step(writes="site/")
async def website(ws):
    await Agent("builder").work(ws, "Make a website in site/.", writes="site/")
    pictures = await render(ws.at("site"), width=800)
    await Agent("builder").work(ws, "Look at /reading/pictures and repair site/.", reading={"pictures": pictures})
```

```toml
[service.render]
pass_env = ["RENDER_KEY"]
options = { url = "https://render.example.com" }
```

You call a service with a workspace, a part of one, or a [version](pipelines.md#versions-and-forks), and then the arguments of its `run`. An editor knows these arguments and the result. The reference of [`Service`](../api/pipelines.md#class-service) and [`Job`](../api/pipelines.md#class-job) has every rule.

Minicomb does the rest: it saves the result and [reuses it](../run/record.md#resuming), retries after a `TransientError`, replaces keys in what the service wrote, shows how it goes, and finds wrong settings before a run starts.

## The class

A class has a `name`, a type for its options, and the method `run`. Minicomb checks the options and `keys` before a run starts, and [`check`](../api/pipelines.md#servicecheck) can look for options that do not work together, if you write one.

All files of the item that `run` needs go into the one folder, because it may have to work after the item's machine is lost. A version returned by another service can be an argument too, but [one from another item](../api/pipelines.md#servicerun) has to be copied into the workspace first.

`run` can also return a `Path`. One below `job.out` still leads there after the record was moved. Make links between your files relative, because an absolute one leads to the old place then.

Minicomb replaces keys in what `run` returns, before the pipeline gets it. What cannot be saved is an error, also in a check, and so is a dictionary in which two names differ only by a key.

## The job

`run` gets a [`Job`](../api/pipelines.md#class-job): the folder that was sent, a folder for what the service wants to keep, and calls to show how it goes, to repeat a part, and to [say what it spent](#what-it-costs). For a result that is too poor to keep, read what `job.reusable` does there, also in a check.

## What it costs

A service that costs money says how much in one line, and minicomb adds that to the cost of the run as it is:

```python
job.spent(Usage(cost_usd=0.02))
```

`Usage` comes from `minicomb.protocols`. Set `is_estimate=True` if the number is not what you are charged, and the run shows it with a `≈`. For what an agent or another model spent, say `of` which one. If you know only the tokens, minicomb [estimates the cost](../setup/providers/README.md#what-it-costs). [`job.spent`](../api/pipelines.md#jobspent) has every rule.

## A service that runs an agent

Some platforms bring agents of their own, as [Harbor](harbor.md) does. Such a service takes one `Agent` as an argument of `run`, not in a list, and the agent's table names the service:

```toml
[agent.solver]
service = "lab"
model = "vercel:your/model"
```

[`job.model(agent)`](../api/pipelines.md#jobmodel) gives the agent's table, and the address and the key of its model. Say [what the agent spent](#what-it-costs) once for each. The class also needs [`check_agent`](../api/pipelines.md#servicecheck_agent), because a service without this method runs no agent.

The agent has no sandbox of minicomb, so its table cannot have `env`, `pass_env` or `privileged`. The call is made again when the agent's harness, model, options or `reply_timeout_s` change. [`harbor.py`](../../src/minicomb/harbor.py) is a whole example.

## When it is interrupted

A service is no part of an agent's session. It is a call of its own, and needs nothing on the item's machine once it has its copy.

By default, `run` starts anew. If the class has `resumes = True`, `job.out` still has what an earlier start of the same call wrote:

```python
class Train(Service[TrainOptions]):
    name = "train"
    resumes = True

    async def run(self, job: Job) -> Version:
        id = job.out / "job-id"
        if not id.exists():
            id.write_text(await self.start(job.folder))
        await self.wait_and_fetch(id.read_text(), job.out)
        return job.kept
```

| What happens | What the service does |
| --- | --- |
| It raises a `TransientError` | It is tried again. With `resumes`, it still has what it wrote. |
| The item's machine is lost | It goes on. Its result is saved before the item starts again. |
| You press Ctrl-C, or your computer crashes | `minicomb resume` starts it again. With `resumes`, it still has what it wrote. |
| It had finished | Its result is reused. |
| Its files, arguments, options or source changed, or you use `--redo` | It starts anew, in an empty folder. |
| The keys of an interrupted call changed or cannot be checked | It starts anew in an empty folder. The old folder stays in the [record](../run/record.md) and may still hold a key. |
| It raises any other error | It starts anew, because what it wrote may be the reason. |
| It was called in a check | The check runs again as a whole, and the service starts anew, also when only the machine was lost. |

**[`run`](../api/pipelines.md#servicerun) has to be idempotent,** which means that starting it twice does no harm. It must never publish or send something twice. Minicomb cannot check this. If the platform takes a name for each job, choose one that is the same for the same work, and it will refuse the second.

If a program can outlive minicomb, make sure it writes only in its own folder. When `run` goes on in that folder, wait for the program to end before using its files. Give the wait a time limit. With a new folder, both programs can run and cost money at once.

A crash can come in the middle of writing a file. So write a finished part under another name first and then rename it, if half of one would look like a whole.
