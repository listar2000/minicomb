# Sandboxes

A sandbox is an isolated machine in which an agent works, or a check runs commands. You choose who provides it in your `minicomb.toml`:

```toml
[sandbox.default]
use = "docker"
image = "python:3.12"
```

| | [`docker`](docker.md), the default | [`modal`](modal.md) | [`sail`](sail.md) |
| --- | --- | --- | --- |
| Where sandboxes run | On your machine | In your account at Modal | In your account at Sail |
| What you need | Docker | An account, and the extra `modal` | An account, and the extra `sail` |
| What it costs | Nothing | What Modal charges | What Sail charges |
| Images | Those based on Debian or Ubuntu, or with `python3`, `ip`, `iptables` and `curl` | Those based on Debian or Ubuntu, or with `python3`, `ip`, `iptables` and `curl` | Those based on Debian or Ubuntu |
| Docker in the sandbox of a check | Does not work | Works | Works |
| Docker in the sandbox of an agent | Does not work | With `privileged = true` | With `privileged = true` |
| An agent with `network = false` | Does not work | Reaches only [the providers of the agents](modal.md) | Reaches only [the providers of the agents, and Sail](sail.md) |
| Calls to Linux that an agent without `privileged` may not make | [More of them](docker.md#what-the-container-may-do), and some browsers need these | A few, such as `keyctl` | A few, such as `keyctl` |
| When a command in `open_sandbox` takes too long | Everything in the sandbox ends, and its files stay | The command ends, with what it started except containers | The command ends, with what it started except containers |
| A run that broke off [finds its files again](../../run/record.md#resuming) | With the same Docker, so on the same computer | With the same account at Modal | With the same account at Sail |

The same pipeline runs on each of them, and the other keys, such as `cpus` and `network`, [mean the same](../../run/settings.md). For any other platform, [write your own](custom.md).

Commands run as root, whatever user the image names. As in a container of Docker with the folders of its image, a program cannot rename a folder that an earlier reply left: `git mv src lib` and `os.rename` fail with "Invalid cross-device link", and `mv` works.
