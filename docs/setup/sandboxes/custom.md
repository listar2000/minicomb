# Write your own sandbox provider

For anyone who wants sandboxes on another platform. It takes two classes, one for the platform and one for a sandbox on it:

```python
# my_plugins.py
from minicomb.shell import ShellSandbox


class Machines:
    def __init__(self, size="small"): ...

    async def create(self, spec): ...  # Start a machine from `spec.image` or `spec.build`, and return a `Machine`.

    async def stop(self, id): ...  # Remove a machine that an earlier run left.

    async def forget(self, saved): ...  # Delete a save.


class Machine(ShellSandbox):
    id: str  # What `Machines.stop` takes.

    async def run(self, script, given, receive, *, argument="", cwd=None, env=None, timeout_s=None): ...

    async def save(self, folder, keep_s): ...  # Keep a copy of a folder, and return what `spec.saved` takes.

    async def stop(self): ...
```

`run` runs a script in `bash`, and [`ShellSandbox`](../../../src/minicomb/shell.py) makes the rest from it: commands, uploads and downloads. The built-in `sail` and `modal` work like this. If your platform has a better way, write `exec`, `upload` and `download` yourself, as `docker` does. The reference of [`SandboxProvider`](../../api/plugins.md#class-sandboxprovider), [`SandboxSpec`](../../api/plugins.md#class-sandboxspec) and [`Sandbox`](../../api/plugins.md#class-sandbox) has every rule.

```toml
[sandbox.default]
use = "my_plugins:Machines"
image = "python:3.12"
options = { size = "large" }
```

[Plug-ins](../README.md#use-your-own) says where minicomb looks for the file. `options` are the arguments of the class, and the rest of the table arrives in `spec`.

An item has one sandbox for all its agents, its [machine](../../glossary.md#machine). It is the one with a `spec.kept`. Your platform has to give two things for it:

- **All that root may do on a Linux machine**, 6.8 or newer: mount file systems, and make networks and control groups. A virtual machine has that, and an ordinary container does not.
- **Saves.** `save` keeps a copy of a folder on the platform while the commands go on, and `create` starts a sandbox from it. When a machine is lost, the item goes on from its last save, and `minicomb export` gets the files of a version from there.

## What takes the most care

- **Stopping a command.** After its time limit, or when the call is cancelled, the command has to end with all that it started, also a process that hides. Whatever else runs in the sandbox [may end with it](../../api/plugins.md#sandboxexec), unless it has a `spec.kept`: there, other agents are at work.
- **A sandbox that has ended.** A platform may report this as an ordinary exit code. [Look, and raise `SandboxEnded`](../../api/plugins.md#class-sandbox).
- **Copying, if you write it yourself.** An agent chose what is in the sandbox, so a link in there must not make `download` write outside its target. For tar files, `unpack` in [`archive.py`](../../../src/minicomb/archive.py) sees to that.
- **Many at once.** Hundreds of sandboxes may start together, so run [`setup`](../../api/plugins.md#class-sandboxspec) once for each combination of image and script, and keep what comes of it.
- **A closed network with a few open hosts.** Agents have to reach their models, also when `network` is off.

## Test it

Minicomb's own tests for sandbox providers can check yours. Get the [repository](https://github.com/listar2000/minicomb), and run them with the folder of your file on Python's path:

```sh
PYTHONPATH=/folder/of/your/file MINICOMB_LIVE_SANDBOX=my_plugins:Machines \
    uv run --all-extras pytest tests/live/test_sandbox.py tests/live/test_fetch.py -k my_plugins
```

They create real sandboxes on your platform. One is skipped, because it cannot list the sandboxes there, so check yourself that none is left. `test_fetch.py` runs a small pipeline, and gets its files back after all sandboxes have ended.
