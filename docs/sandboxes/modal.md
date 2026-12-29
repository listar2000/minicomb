# Modal

The sandbox provider `modal` runs each sandbox as a virtual machine in your account at [Modal](https://modal.com), so many items can run at once without filling up your machine.

```toml
[sandbox.default]
use = "modal"
image = "python:3.12"
```

It needs the extra `modal`, so write `minicomb[modal]` in the [install command](../../README.md#a-first-run). It also needs a token. Put the token in `.env` as `MODAL_TOKEN_ID` and `MODAL_TOKEN_SECRET`, or run `uvx modal token new`. A sandbox can live for up to 24 hours.

With `network = false`, an agent's sandbox still reaches the service of its model over HTTPS, and nothing else.

## Docker inside a sandbox

Docker works in each sandbox whose image has it, such as the packages `docker.io` and `docker-compose` of Debian 13 or newer. Nothing starts it by itself, so the agent runs `dockerd > /tmp/dockerd.log 2>&1 &` first. The time limit of a command does not stop the containers that it started.

## Without a virtual machine

As a virtual machine, a sandbox has its own Linux kernel, so programs behave as on any other machine. Modal also has [another runtime](https://modal.com/docs/guide/runtime-and-platform), gVisor, which imitates the kernel. Some programs fail there, Docker among them. If you need it anyway, for example to compare with earlier runs, choose it with an option:

```toml
[sandbox.default]
use = "modal"
image = "python:3.12"
options = { runtime = "gvisor" }
```
