# Modal

The sandbox provider `modal` runs each sandbox in your account at [Modal](https://modal.com), so many items can run at once without filling up your machine.

```toml
[sandbox.default]
use = "modal"
image = "python:3.12"
```

It needs the extra `modal`, which the [install command](../../README.md#a-first-run) has, and a token. Put the token in `.env` as `MODAL_TOKEN_ID` and `MODAL_TOKEN_SECRET`, or run `uvx modal token new`. A sandbox can live for up to 24 hours.

With `network = false`, an agent's sandbox still reaches the service of its model over HTTPS, and nothing else.

## Docker inside a sandbox

An agent may need Docker, for example to try a task that has a Compose file. That fails in Modal's default runtime. With this option, each sandbox is a virtual machine with its own Linux kernel, where Docker works:

```toml
[sandbox.default]
use = "modal"
build = "sandbox"  # a folder with a Dockerfile that installs Docker
options = { runtime = "vm" }
```

The image needs Docker, such as the packages `docker.io` and `docker-compose` of Debian 13 or newer. Nothing starts it by itself, so the agent runs `dockerd > /tmp/dockerd.log 2>&1 &` first. The time limit of a command does not stop the containers that it started.
