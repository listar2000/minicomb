# Sail

The sandbox provider `sail` runs each sandbox as a virtual machine in your account at [Sail](https://docs.sailresearch.com/sailboxes), so many items can run at once without filling up your machine.

```toml
[sandbox.default]
use = "sail"
image = "python:3.12"
```

It needs the extra `sail`, so write `minicomb[sail]` in the [install command](../../README.md#a-first-run). It also needs a key: put it in `.env` as `SAIL_API_KEY`, or run `uvx sail auth login`.

- **The image** has to be based on Debian or Ubuntu, and to come from Docker Hub, GitHub or another [registry that Sail supports](https://docs.sailresearch.com/sailboxes-images). Sail adds a few programs to it, such as `git`, `curl` and `python3`.
- **A tag keeps its first version.** Sail remembers which image `me/tools:latest` was when your account first used it. So give a new version of your image a new tag.
- **`cpus` and `memory_mb` are limits.** You pay for what a sandbox really uses. The system takes up to 1 GB of the memory, and a program that needs more than the rest is killed. Your [plan](https://docs.sailresearch.com/pricing) limits the CPUs of all sandboxes that run at once.
- **With `network = false`,** an agent's sandbox still reaches the service of its model, on every port and not only over HTTPS, and Sail's own address. It reaches nothing else.
- **A command's output may have a gap** if the connection to Sail breaks while it runs. If its end is missing, `exec` raises an error that minicomb treats as passing. A gap before that goes unnoticed, so let a long command write what matters to a file. Copying a folder is safe, because minicomb checks that all of it has arrived.

## Docker inside a sandbox

Docker works in the sandbox that a check opens with [`open_sandbox`](../pipelines.md#running-commands), if its image has it, such as the packages `docker.io` and `docker-compose` of Debian 13 or newer. Nothing starts it by itself, so the check runs `dockerd > /tmp/dockerd.log 2>&1 &` first. The time limit of a command does not stop the containers that it started.

Docker does not work for an agent. All agents of an item share one machine, each in a container of its own, and a container that may start others could reach them.
