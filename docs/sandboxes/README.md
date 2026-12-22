# Sandboxes

A sandbox is an isolated machine in which an agent works, or a check runs commands. This page is for choosing who provides it. You name the sandbox provider in the settings:

```toml
[sandbox.default]
use = "docker"
image = "python:3.12"
```

| | [`docker`](docker.md), the default | [`modal`](modal.md) |
| --- | --- | --- |
| Where sandboxes run | On your machine | In your account at Modal |
| What you need | Docker | An account, and the extra `modal` |
| What it costs | Nothing | What Modal charges |
| Docker inside a sandbox | Does not work | Works with `runtime = "vm"` |
| An agent with `network = false` | Does not work | Reaches only the service of its model |

You can also [write your own](custom.md).

The image needs bash. Commands run as root, whatever user the image names. The other keys, such as `cpus` and `network`, mean the same with each provider, and [settings](../settings.md) shows them all.
