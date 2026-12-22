# Docker

The sandbox provider `docker` runs each sandbox as a container on your machine. It is the default.

```toml
[sandbox.default]
use = "docker"
image = "python:3.12"
```

It needs a running Docker and the `docker` command, and no account.

- A Dockerfile is built with a network, also for a sandbox that has none.
- An image that it built can stay on the disk when minicomb is killed. Images called `minicomb-*` are safe to remove while nothing runs.
