# Docker

The sandbox provider `docker` runs each sandbox as a container on your machine. It is the default.

```toml
[sandbox.default]
use = "docker"
image = "python:3.12"
```

It needs a running Docker and the `docker` command, and no account. On Linux, your user has to be [in the group `docker`](https://docs.docker.com/engine/install/linux-postinstall/). It is tested on Linux with Docker 26.1.5, as Debian 13 has it, and with Docker 29.10.2. Podman is not supported.

- A Dockerfile is built with a network, also for a sandbox that has none.
- An agent needs `network = true`. It has to reach its model, and Docker cannot open a closed network for one host. A sandbox without an agent, such as that of a check, can do without a network.
- Alpine is only for the sandbox of a check, because it lacks [what an agent needs](../harnesses/README.md#where-it-runs).
- For each reply, the files that the agent sees are copied into its container, and back when it is done. For a folder with 5,000 files, both together take about 5 seconds, and 20 when six agents do it at once. For larger folders, use [Modal](modal.md) or [Sail](sail.md), which copy only what changed.
- When a command takes too long, its container starts again. The files stay, but a server that an earlier command left running ends too.
- What an agent's sandbox needs is installed on top of your image once, and stays in the cache of BuildKit, which builds Docker's images. If your Docker is the package `docker.io` of Debian or Ubuntu, add `docker-buildx`, or each sandbox installs everything again.
- When minicomb is killed, containers and images that it made can stay until the run goes on. Those called `minicomb-*` are safe to remove while nothing runs.
