# Harbor

The trial runner `harbor` runs and grades Harbor tasks with [Harbor](https://www.harborframework.com). This page is for anyone who measures tasks with [`solve`](pipelines.md#harbor-tasks) or the checks beside it.

```toml
[trials]
use = "harbor"
options = { environment = "modal" }

[agent.solver]
harness = "terminus-2"
model = "your/model"
```

It needs the extra `harbor`. To install it, write `minicomb[harbor]` in the [install command](../README.md#a-first-run).

`environment` says where the trials run. It can be `docker`, which is the default, `modal`, or any other type of Harbor environment that needs no key. Other services do not work, because Harbor takes their keys only from environment variables, where a task could read them. Variables for a proxy, such as `HTTPS_PROXY`, are not passed on to Harbor either, because they can hold a password.

## Solvers

A solver runs in an agent of Harbor, not in one of minicomb's [harnesses](harnesses/README.md), so it needs a table of its own that names one. [Settings](settings.md#solvers) says what each key means there. Minicomb's default, `pi`, does not work: Harbor has an agent of that name too, but it refuses the endpoint's address without more options.

`terminus-2` runs on your machine and works in the task's sandbox from there. Most other Harbor agents, such as `claude-code`, are installed in that sandbox and need the key there, so the solver could read it. With `docker`, the key is then also in the list of processes of your machine while a command of the agent runs.

If the solver should have no network, write `network_mode = "no-network"` under `[agent]` in `task.toml`. Harbor then installs the agent first, and still lets it reach its endpoint. Under `[environment]`, it could not install one.

## Cost

Harbor does not know the cost of every solver. Its `pi`, for example, reports only the tokens, except with OpenRouter. Give the model's prices, in US dollars per million tokens, and minicomb works the cost out:

```toml
[trials.options]
environment = "modal"

[trials.options.prices."your/model"]
input = 0.3
cached_input = 0.03
output = 1.2
```

A cost that Harbor reports is used as it is. One that minicomb works out is only as good as what the agent reports to Harbor. It is much too high if the agent leaves out the cached tokens, and too low if the service charges more for tokens written to its cache, because those count as `input` or not at all.
