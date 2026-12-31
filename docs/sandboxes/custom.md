# Write your own sandbox provider

For anyone who wants sandboxes on another platform. It takes two classes, one for the platform and one for a sandbox on it:

```python
# my_plugins.py
from minicomb.shell import ShellSandbox


class Machines:
    mounts = False  # Whether root in a sandbox may do all that root may do on a Linux machine.
    saves = False  # Whether a sandbox has `save`.

    def __init__(self, size="small"): ...

    async def create(self, spec): ...  # Start a machine from `spec.image` or `spec.build`, and return a `Machine`.

    async def stop(self, id): ...  # Remove a machine that an earlier run left.

    async def forget(self, saved): ...  # Delete a save. Only called if it `saves`.


class Machine(ShellSandbox):
    id: str  # What `Machines.stop` takes.

    async def run(self, script, given, receive, *, argument="", cwd=None, env=None, timeout_s=None): ...

    async def restart(self): ...  # End everything that runs, and keep the files. Only called without `mounts`.

    async def stop(self): ...
```

`run` runs a script in `bash`, and [`ShellSandbox`](../../src/minicomb/shell.py) makes the rest from it: commands, uploads and downloads. The built-in `sail` and `modal` work like this. If your platform has a better way, write `exec`, `upload` and `download` yourself, as `docker` does. The docstrings of `SandboxProvider` and `Sandbox` in [`protocols.py`](../../src/minicomb/protocols.py) are the specification.

```toml
[sandbox.default]
use = "my_plugins:Machines"
image = "python:3.12"
options = { size = "large" }
```

[Plug-ins](../plugins.md#use-your-own) says where minicomb looks for the file. `options` are the arguments of the class, and the rest of the table arrives in `spec`.

Start with both `False`. Then each agent and each command has a sandbox of its own, and [the files are in the record](../record.md#every-version-of-the-files). With `mounts`, an item has one sandbox for all of them, which is faster, above all with many files. Only this sandbox has a `spec.kept`, and only there does root need such rights. That needs `saves` too, because otherwise an item starts again from nothing when its sandbox is lost.

## What takes the most care

- **Stopping a command.** After its time limit, or when the call is cancelled, the command has to end with all that it started, also a process that hides. Whatever else runs in the sandbox may end with it, so the simplest way is to start the sandbox again with its files.
- **Processes in the background.** `run` returns when the command itself has ended, even if a server that it started still holds the output open.
- **A sandbox that has ended.** Every method but `stop` then raises `SandboxEnded`. A platform may report this as an ordinary exit code, such as 137, so look.
- **Copying, if you write it yourself.** Remove files that the source lacks, and keep modes and links. An agent chose what is in the sandbox, so a link in there must not make `download` write outside its target. For tar files, `unpack` in [`archive.py`](../../src/minicomb/archive.py) sees to that.
- **Running `spec.setup` once.** It is a script that prepares the image. Keep its result for the next sandbox with the same image and script, because hundreds may start at once.
- **A closed network with a few open hosts.** Agents have to reach their models, so `spec.reachable` names the hosts that stay open when `spec.network` is off. Raise `SettingsError` if your platform cannot do that.
- **Leaving nothing behind.** The platform has to end a sandbox after `spec.lifetime_s`, even if minicomb has died.

## Test it

Minicomb's own tests for sandbox providers can check yours. Get the [repository](https://github.com/listar2000/minicomb), and run them with the folder of your file on Python's path:

```sh
PYTHONPATH=/folder/of/your/file MINICOMB_LIVE_SANDBOX=my_plugins:Machines \
    uv run --all-extras pytest tests/live/test_sandbox.py tests/live/test_fetch.py -k my_plugins
```

They create real sandboxes on your platform. One is skipped, because it cannot list the sandboxes there, so check yourself that none is left. `test_fetch.py` runs a small pipeline, and gets its files back after all sandboxes have ended.
