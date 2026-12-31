# Modal

The sandbox provider `modal` runs each sandbox as a virtual machine in your account at [Modal](https://modal.com), so many items can run at once without filling up your machine.

```toml
[sandbox.default]
use = "modal"
image = "python:3.12"
```

It needs the extra `modal`, so write `minicomb[modal]` in the [install command](../../../README.md#a-first-run). It also needs a token. Put the token in `.env` as `MODAL_TOKEN_ID` and `MODAL_TOKEN_SECRET`, or run `uvx modal token new`. A sandbox can live for up to 24 hours.

With `network = false`, an item's machine still reaches the provider of each agent in the settings over HTTPS, except those that only Harbor has, and nothing else. All agents of the item share the machine, so each reaches the providers of the others too.

Each reply, and each command of a check, leaves about four processes on the machine that have ended, because nothing at Modal collects them. They do nothing, and those of 1,000 replies take about 50 MB of memory. Only an item with more than 15,000 replies and commands would come to the limit of its machine, 65,536 processes.

## Docker inside a sandbox

Docker works in the sandbox that a check opens with [`open_sandbox`](../../write/pipelines.md#running-commands), if its image has it, such as the packages `docker.io` and `docker-compose` of Debian 13 or newer. Nothing starts it by itself, so the check runs `dockerd > /tmp/dockerd.log 2>&1 &` first. The time limit of a command does not stop the containers that it started.

An agent can start Docker in the same way if its table in the [settings](../../run/settings.md) says `privileged = true`. All agents of an item share one machine, each in a container of its own, and this one then has all rights on that machine. So if it wanted to, it could read and change what the others do. Its containers end with each of its replies, and its images stay until the loop or session ends. Each file of the workspace that it changes is written once more after the reply, because something that it leaves on the machine, such as a loop device, may go on writing to the first one.
