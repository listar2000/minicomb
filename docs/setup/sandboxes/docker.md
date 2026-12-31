# Docker

The sandbox provider `docker` runs each sandbox as a container on your machine. It is the default.

```toml
[sandbox.default]
use = "docker"
image = "python:3.12"
```

It needs a running Docker and the `docker` command, and no account. On Linux, your user has to be [in the group `docker`](https://docs.docker.com/engine/install/linux-postinstall/). It is tested on Linux with Docker 26.1.4 and 29.10.2. Podman is not supported. We have not tried Docker Desktop on a Mac.

An item has one container, in which all its agents work. That needs Linux 6.8 or newer, which `uname -r` shows, and [some rights](#what-the-container-may-do) that ordinary containers do not have. Before a run with an agent pays for anything, minicomb tries such a container for a moment, and an error says what your Docker refuses. If only something passing was wrong, such as a download, start the run again. Amazon Linux 2023 had an older one until August 2026, and [can be updated](https://docs.aws.amazon.com/linux/al2023/ug/kernel-update.html).

- A Dockerfile is built with a network, also for a sandbox that has none.
- An agent needs `network = true`. It has to reach its model, and Docker cannot open a closed network for one host. A sandbox without an agent, such as that of a check, can do without a network.
- The image has to be based on Debian or Ubuntu, or to have `python3`, `ip`, `iptables` and `curl`. Alpine is only for a sandbox that a check opens.
- When a command in a sandbox that a check opened takes too long, its container starts again. The files stay, but a server that an earlier command left running ends too.
- What an agent's sandbox needs is installed on top of your image once, and stays in the cache of BuildKit, which builds Docker's images. If your Docker is the package `docker.io` of Debian or Ubuntu, add `docker-buildx`, or each sandbox installs everything again.
- When minicomb is killed, containers and images that it made can stay until the run goes on. Those called `minicomb-*` are safe to remove while nothing runs.

## Where the files are

An item's files and the sessions of its agents are in a Docker volume called `minicomb-*`, which stays when the container is gone. So a run that broke off [goes on from there](../../run/record.md#resuming), and `minicomb export` finds the files. The volume can hold what an agent read, and keys too if an agent wrote them down.

Minicomb removes a volume when its last save is 30 days old. A later run does that, whatever it works on, and leaves volumes alone that minicomb did not make. To remove all of them at once, while nothing runs, also the new ones and those of everybody else who uses this Docker:

```sh
docker volume ls --quiet --filter label=minicomb.save --filter 'name=^minicomb-[0-9a-f]{32}$' | xargs docker volume rm
```

`docker volume prune --all` deletes them too, and `docker system prune` does not. An item whose volume is gone makes its calls again and pays for them again, and so does one that goes on with another Docker, such as on another computer. If you bring a volume back from a backup, make it with its old name and the label `minicomb.save=SECONDS`, the time when it was first made, in seconds since 1970. Without them, minicomb refuses it.

## What the container may do

The container of an item gives each agent files, processes and a network of its own. For that, it has more rights than an ordinary container, though it is not `--privileged` and gets no devices of your computer:

| Right | What it is for |
| --- | --- |
| `SYS_ADMIN` | Mounts and namespaces, so that each agent has its own files and processes |
| `NET_ADMIN` | A network for each agent |
| `SYS_PTRACE` | Letting a command into the box of its agent |
| `SYS_RESOURCE` | Raising the limit of open files, and keeping a box alive when its memory runs out |

Docker's seccomp and AppArmor are off for it. So **whoever is root in that container could probably take over your computer,** and can read the files and keys of all agents of the item. Only minicomb and the programs of your image that it calls are. Use an image that you trust.

An agent is root only inside a box of its own, with the rights of an ordinary container. The box refuses many calls to Linux through which one can get out, such as new user namespaces, mounts, `bpf` and `io_uring`. So a program that makes a sandbox of its own, such as a browser, may need its option to go without. The box still protects your computer less than an ordinary container does: Docker lists what is allowed and minicomb what is refused, there is no AppArmor, and an agent that got out would be in the container with the strong rights.

For agents that you don't trust, use [Modal](modal.md) or [Sail](sail.md), where the machine is not yours.
