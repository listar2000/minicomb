# Write your own sandbox provider

For anyone who wants sandboxes on another platform. A sandbox provider is a class with one method, `create`. It returns a sandbox with four. The docstrings of `SandboxProvider` and `Sandbox` in [`protocols.py`](../../src/minicomb/protocols.py) are the specification, and this is its outline:

```python
# my_plugins.py
class Machines:
    def __init__(self, size="small"): ...

    async def create(self, spec): ...  # Start a machine from `spec.image` or `spec.build`, and return it.


class Machine:
    async def exec(self, command, *, cwd=None, env=None, stdin=None, timeout_s=None, on_output=None): ...

    async def upload(self, source, target): ...  # Make the sandbox's folder equal the local one.

    async def download(self, source, target): ...  # The other way round.

    async def stop(self): ...
```

```toml
[sandbox.default]
use = "my_plugins:Machines"
image = "python:3.12"
options = { size = "large" }
```

[Plug-ins](../plugins.md#use-your-own) says where minicomb looks for the file. `options` are the arguments of the class, and the rest of the table arrives in `spec`.

## What takes the most care

- **Stopping a command.** After its time limit, or when the call is cancelled, everything that the command started has to end too, not only its first process.
- **Processes in the background.** `exec` returns when the command itself has ended, even if a server that it started still holds the output open.
- **A sandbox that has ended.** Every method but `stop` then raises `TransientError`. A platform may report this as an ordinary exit code, such as 137, so look.
- **Copying.** Remove files that the source lacks, and keep modes and links. An agent chose what is in the sandbox, so a link in there must not make `download` write outside its target. If you copy with tar files, `pack` and `unpack` in [`archive.py`](../../src/minicomb/archive.py) do all this on your side.
- **Running `spec.setup` once.** It is a script that prepares the image. Keep its result for the next sandbox with the same image and script, because hundreds may start at once.
- **A closed network with a few open hosts.** Agents have to reach their models, so `spec.reachable` names the hosts that stay open when `spec.network` is off. Raise `SettingsError` if your platform cannot do that.
- **Leaving nothing behind.** The platform has to end a sandbox after `spec.lifetime_s`, even if minicomb has died.

## Test it

Minicomb's own tests for sandbox providers can check yours. Get the [repository](https://github.com/listar2000/minicomb), and run them with the folder of your file on Python's path:

```sh
PYTHONPATH=/folder/of/your/file MINICOMB_LIVE_SANDBOX=my_plugins:Machines \
    uv run --all-extras pytest tests/live/test_sandbox.py -k my_plugins
```

They create real sandboxes on your platform. The last one is skipped, because it cannot list the sandboxes there, so check yourself that none is left.
