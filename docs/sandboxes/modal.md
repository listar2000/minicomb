# Modal

The sandbox provider `modal` runs each sandbox as a virtual machine in your account at [Modal](https://modal.com), so many items can run at once without filling up your machine.

```toml
[sandbox.default]
use = "modal"
image = "python:3.12"
```

It needs the extra `modal`, so write `minicomb[modal]` in the [install command](../../README.md#a-first-run). It also needs a token. Put the token in `.env` as `MODAL_TOKEN_ID` and `MODAL_TOKEN_SECRET`, or run `uvx modal token new`. A sandbox can live for up to 24 hours.

With `network = false`, an agent's sandbox still reaches the service of its model over HTTPS, and nothing else.

Each turn, and each command of a check, leaves about four processes on the machine that have ended, because nothing at Modal collects them. They do nothing, and those of 1,000 turns take about 50 MB of memory. Only an item with more than 15,000 turns and commands would come to the limit of its machine, 65,536 processes.

## Docker inside a sandbox

Docker works in the sandbox that a check opens with [`open_sandbox`](../pipelines.md#running-commands), if its image has it, such as the packages `docker.io` and `docker-compose` of Debian 13 or newer. Nothing starts it by itself, so the check runs `dockerd > /tmp/dockerd.log 2>&1 &` first. The time limit of a command does not stop the containers that it started.

Docker does not work for an agent. All agents of an item share one machine, each in a container of its own, and a container that may start others could reach them.
