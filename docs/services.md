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

You call a service with a workspace, a part of one, or a [version](pipelines.md#versions-and-forks), and then the arguments of its `run`. An editor knows these arguments and the result. The docstrings of `Service` and `Job` in [`service.py`](../src/minicomb/pipeline/service.py) are the specification.

Minicomb does the rest: it saves the result and [reuses it](record.md#resuming), retries after a `TransientError`, replaces keys in what the service wrote, shows how it goes, and finds wrong settings before a run starts.

## The class

- **`name`** is that of its table in the settings and of its folder in the record.
- **The options** are a dataclass, whose names and types minicomb checks before a run starts. A field can be a `str`, `bool`, `int` or `float`, a `list` of them, a `dict` from `str` to them, `Any`, or one of these `| None`. Write `Service[dict[str, Any]]` instead if another program checks them.
- **`keys`** names the environment variables that it always needs. The settings still have to pass them with `pass_env`, so that a person decides which keys go where. A key never belongs in `options`, because the record shows those.
- **`check`** is optional. It raises `SettingsError` for options that cannot work together.
- **`run`** does the work. It can take JSON values and dataclasses, and return these, versions, and a `Path`. One below `job.out` still leads there after the record was moved. Make links between your files relative, because an absolute one leads to the old place then. All files of the item that it needs go into the one folder, because it may have to work after the item's machine is lost. A version that a service returned for the same item can be an argument too. What one made for another item has to be copied into the workspace first, with `ws.copy`.

`self.options` and `self.env` are there in `check` and `run`, but not when the file is imported, so the class can have no `__init__`. Each run has an object of its own.

Minicomb replaces keys in what `run` returns, before the pipeline gets it. What cannot be saved is an error, also in a check, and so is a dictionary in which two names differ only by a key.

A service cannot change the workspace. It returns files, and the pipeline decides what to copy, or which agent gets them as `reading`. Its code runs on your computer, as the pipeline's own does.

## The job

- **`job.folder`** is the copy that was sent. A link in it that leads out of the folder is an error, because it would send a file of your computer.
- **`job.out`** is a folder in the record, for what the service wants to keep. `job.kept` has its files as a version, to return.
- **`job.tell("2 of 5 pages")`** shows how it goes, in place of the last line.
- **`await job.retrying(part)`** repeats only that part after a `TransientError`. Otherwise the whole `run` starts again.
- **`job.reusable = False`** says that the result is too poor to keep, so the call is made again when the item goes on. In a check it changes nothing, because the verdict of the check is saved with the loop or the `verify` around it. If a check cannot judge such a result, let it raise a `TransientError`.

## A service that runs an agent

Some platforms bring agents of their own, as [Harbor](harbor.md) does. Such a service takes one `Agent` as an argument of `run`, not in a list, and the agent's table names the service:

```toml
[agent.solver]
service = "lab"
model = "vercel:your/model"
```

- **`settings, endpoint = job.model(agent)`** gives the agent's table, and the address and the key of its model.
- **`job.spent(settings, usage)`** adds what the agent spent to the cost of the run. Call it once for each `job.model`. Without it, the run says that some cost is unknown.
- **`async def check_agent(self, agent, provider)`** raises `SettingsError` for an agent that the service cannot run. A service without this method runs none.

The agent has no sandbox of minicomb, so its table cannot have `env`, `pass_env` or `privileged`. The call is made again when the agent's harness, model, options or `reply_timeout_s` change. [`harbor.py`](../src/minicomb/harbor.py) is a whole example.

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
| The keys of an interrupted call changed or cannot be checked | It starts anew in an empty folder. The old folder stays in the [record](record.md) and may still hold a key. |
| It raises any other error | It starts anew, because what it wrote may be the reason. |
| It was called in a check | The check runs again as a whole, and the service starts anew, also when only the machine was lost. |

**`run` has to be idempotent,** which means that starting it twice does no harm. It can start again when its work was already done and only the result got lost. That may cost time or money, but it must not send an email twice or publish twice. Minicomb cannot check this. If the platform takes a name for each job, choose one that is the same for the same work, and it will refuse the second.

If a program can outlive minicomb, make sure it writes only in its own folder. When `run` goes on in that folder, wait for the program to end before using its files. Give the wait a time limit. With a new folder, both programs can run and cost money at once.

A crash can come in the middle of writing a file. So write a finished part under another name first and then rename it, if half of one would look like a whole.
