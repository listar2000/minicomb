# Harbor

The trial runner `harbor` runs and grades Harbor tasks with [Harbor](https://www.harborframework.com). This page is for anyone who measures tasks with [`solve`](pipelines.md#harbor-tasks) or the checks beside it.

Minicomb gives Harbor a task and a solver, and gets back rewards and the files that Harbor wrote. All between the two is Harbor's work. So you can use any agent and any sandbox service that Harbor has, also those that minicomb itself does not support.

```toml
[trials]
use = "harbor"
pass_env = ["MODAL_TOKEN_ID", "MODAL_TOKEN_SECRET"]

[trials.options]
environment = { type = "modal" }
retry = { max_retries = 2 }

[agent.solver]
harness = "terminus-2"
model = "your/model"
```

It needs the extra `harbor`. To install it, write `minicomb[harbor]` in the [install command](../README.md#a-first-run). For a service other than Modal, add Harbor's own extra for it, such as `--with "harbor[daytona]"`.

## Options

`[trials.options]` is Harbor's own [job configuration](https://docs.harborframework.com/jobs/configs), and minicomb passes it on as it is. Only the tasks, the agents, the number of trials and the folder for the results are not yours to set, because `solve` decides them. A key that Harbor does not know is an error. Write paths in full, because Harbor does not run in the folder of your settings.

`environment.type` says where the trials run. Without it, that is `docker` on your machine. Harbor lists [the others](https://docs.harborframework.com/sandboxes/pre-integrated-sandboxes).

`retry` has Harbor repeat a trial after a fault that is not the solver's, such as one of the sandbox service. Without it, such a fault can cost the trial its reward, or even count as a failure of the solver.

## Keys

Harbor gets the key of the solver's endpoint, and only a few of your environment variables, such as `PATH`, `HOME` and `DOCKER_HOST`. `pass_env` names what else it needs: the key of the service where the trials run, or a proxy such as `HTTPS_PROXY`. The values come from the [same places](settings.md#keys) as other keys, and a run does not start while one is missing.

**A task can read each variable that `pass_env` names,** for example with `${NAME}` in its `task.toml`. So name only what Harbor needs, and choose a key with few rights that is easy to revoke.

Minicomb [replaces the values](settings.md#keys-for-an-agent) of these variables in all files that it saves. So set anything that is not a secret, such as a region, under `environment.kwargs`.

If a service can keep its login in a file in your home folder, as Modal does after `modal token set`, a task cannot read it, and you need no `pass_env`.

## Solvers

A solver runs in an agent of Harbor, not in one of minicomb's [harnesses](harnesses/README.md), so it needs a table of its own that names one. [Settings](settings.md#solvers) says what each key means there.

`terminus-2` runs on your machine and works in the task's sandbox from there. Most other Harbor agents, such as `claude-code`, are installed in that sandbox and need the key there, so the solver could read it. With `docker`, the key is then also in the list of processes of your machine while a command of the agent runs.

Harbor passes the endpoint's address to its agent, and some agents want it in a form of their own. `claude-code` adds `/v1` itself, so give it an endpoint without that part:

```toml
[endpoint.claude]
url = "https://ai-gateway.vercel.sh"
key_env = "AI_GATEWAY_API_KEY"

[agent.solver]
harness = "claude-code"
model = "your/model"
endpoint = "claude"
```

Harbor's `pi`, which is not minicomb's harness of that name, has to know the kind of API: `options = { model_api = "openai-completions" }`.

If the solver should have no network, write `network_mode = "no-network"` under `[agent]` in `task.toml`. Harbor then installs the agent first, and still lets it reach its endpoint. Under `[environment]`, it could not install one.

## Cost

The cost of a solver is what Harbor reports. Harbor does not know it for every agent and model, and then minicomb shows `$ ?`. It still counts the tokens.
