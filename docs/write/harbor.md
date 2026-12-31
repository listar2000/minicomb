# Harbor

[Harbor](https://www.harborframework.com) runs agents at programming tasks and grades their work. Minicomb makes the tasks, and measures them with [`solve`](../api/harbor.md#solve) and the [checks for tasks](../api/harbor.md). So you can use any agent and any sandbox service that Harbor has, also those that minicomb itself does not support.

## Your first task

This pipeline turns an idea into a task. If every solver passes it, the author gets to make it harder. Save it as `tasks.py` in an empty folder:

```python
from minicomb import Agent, Rubric, step
from minicomb.harbor import noop_fails, oracle_passes, solve, valid

author, judge, solver = Agent("author"), Agent("judge"), Agent("solver")

WRITE = """
Write a Harbor task for the idea below, and make up the program and the data that it needs.
Your working folder is the task: task.toml goes straight into it, not into a folder of its own.
Leave the task's network on.
"""
HARDEN = "All four solvers passed. See how, and add a fair difficulty that they would miss."

fair = Rubric(
    judge,
    {
        "open": "The instruction does not give the solution away.",
        "fair": "The tests check only what the instruction asks for.",
    },
)
checks = [valid, oracle_passes, noop_fails, fair]


@step(input="idea.md", writes="task/")
async def environment(ws):
    task = ws.at("task")
    await author.work(task, WRITE + await ws.read("idea.md"), until=checks)

    trials = await solve(task, solver, times=4)
    if trials.passes == 4:
        await author.work(task, HARDEN, until=checks, reading={"trials": trials.logs})
        trials = await solve(task, solver, times=4)

    return {"pass_rate": trials.pass_rate}
```

A task is a folder with `task.toml`, `instruction.md`, `environment/Dockerfile`, `solution/solve.sh` and `tests/test.sh`. When a solver has ended, the tests run and write the reward to `/logs/verifier/reward.txt`, usually 1 or 0. [Harbor's own pages](https://docs.harborframework.com/tasks/overview) describe each file. `valid` only reads these files, so it comes first. The other two run a trial each: with the task's own solution, which has to pass, and with an empty one, which has to fail. A [trial](../api/harbor.md#class-trial) has the reward, the files and the cost.

Beside it, save these settings as `minicomb.toml`. The author and the judge use `[agent.default]`:

```toml
[agent.default]
model = "vercel:anthropic/claude-haiku-5.5"

[agent.solver]
service = "harbor"
harness = "terminus-2"
model = "vercel:anthropic/claude-haiku-5.5"
```

If you have not used minicomb before, do the [first run](../../README.md#a-first-run) first. Then install minicomb again with the extra `harbor`: write `minicomb[harbor]` in the install command. Harbor also needs Docker Compose. On Linux, that can be a package of its own: `docker-compose-v2` of Ubuntu, or `docker-compose` of Debian 13.

**The trials run on your machine, with Docker.** There, a `docker-compose.yaml` of a task can mount any of your folders. If you don't trust what your agents write, [use Modal](#many-at-once).

An item is a file with an idea:

```sh
mkdir ideas
echo "An invoice program whose totals are a few cents off." > ideas/invoices.md
minicomb run tasks.py:environment ideas/invoices.md
```

If the judge turned the task down, as in four of our six runs with Claude Haiku 5.5, try once more with `minicomb resume --rejected`. When the item is done, `minicomb export --to made` copies the task to `made/<name of the item>/task/`. To go on until some solvers fail, put the last part in a loop, or use [`harden`](pipelines.md#revising-a-task).

### Many at once

Let the agents and the trials work at Modal. Add this to the settings:

```toml
[sandbox.default]
use = "modal"

[service.harbor.options]
environment = { type = "modal", kwargs = { sandbox_idle_timeout_secs = 1800 } }
retry = { max_retries = 2, min_wait_sec = 10 }
```

The extra `harbor` includes what Modal needs. Also save your token once with `uvx modal token set`, because Harbor looks for it in your home folder, or name its two variables in [`pass_env`](#keys). [Other services](#keys) need a key.

## Options

`[service.harbor.options]` is Harbor's own [job configuration](https://docs.harborframework.com/jobs/configs), and minicomb passes it on as it is. `solve` itself decides the tasks, the agents, the number of trials and the folder for the results. A key that Harbor does not know is an error. Write paths in full, because Harbor does not run in the folder of your settings.

`environment.type` says where the trials run, and `[sandbox]` does not count for them. Without it, that is `docker` on your machine, with [Docker Compose](#your-first-task). It has room for about 30 trials at once, because each has a network of its own. Harbor lists [the others](https://docs.harborframework.com/sandboxes/pre-integrated-sandboxes).

`retry` has Harbor repeat a trial after a fault that is not the solver's, such as one of the sandbox service, and after any error that Harbor does not know. When no retry is left, the trial has no reward, and its `error` names the fault. If an error that Harbor does not know is the solver's own, `override_error_policy = { NameOfTheError = { should_retry = false } }` keeps the reward. A refusal or a full context counts as the solver's own failure.

`artifacts` names files or folders in the solver's sandbox that Harbor keeps for each trial, in the trial's `artifacts/`. With `artifacts = ["/app"]`, for a task whose solver works in `/app`, you and your agents can see what each solver left there. Leave out what is large with `{ source = "/app", exclude = ["node_modules"] }`.

Harbor stops its sandboxes, also when you cancel a run. It can miss one that Modal is still creating at that moment, and Modal lets that one run for a day. With `sandbox_idle_timeout_secs`, Modal stops a sandbox in which no command has run for that long, here half an hour.

## Keys

Harbor gets the key of the solver's provider, and only a few of your environment variables, such as `PATH`, `HOME` and `DOCKER_HOST`. `pass_env` names what else it needs, such as the key of the service where the trials run:

```toml
[service.harbor]
pass_env = ["DAYTONA_API_KEY"]

[service.harbor.options]
environment = { type = "daytona" }
retry = { max_retries = 2, min_wait_sec = 10 }
```

Such a service also needs Harbor's own extra for it: add `--with "harbor[daytona]"` when you install minicomb. The values of the variables come from the [same places](../run/settings.md#keys) as other keys, and a run does not start while one is missing, or while Harbor says that it cannot use the service.

**A task can read a variable that `pass_env` names,** for example with `${NAME}` in its `task.toml`. A [grader](#tasks-that-a-model-grades) may need that, but no task needs the key of the service where the trials run. So when the `type` of the environment is `sail`, `modal` or `daytona`, minicomb refuses a task whose `task.toml` or Compose file asks for one that begins with `SAIL_`, `MODAL_` or `DAYTONA_`, and the trial's `error` says so. With any other `type` or an `import_path`, assume that a task can read the key of the service. Your own files in `extra_docker_compose` are not checked. Name only what Harbor needs, and choose a key with few rights that is easy to revoke. When trials run in `docker`, a `docker-compose.yaml` of the task can also mount a folder of your machine. You can also name `MODAL_TOKEN_ID` and `MODAL_TOKEN_SECRET`, but a task cannot read the token that `modal token set` saved.

Minicomb [replaces the values](../run/settings.md#keys-for-an-agent) of these variables in all files that it saves. So set anything that is not a secret, such as a region, under `environment.kwargs`.

## Solvers

A solver runs in an agent of Harbor, not in one of minicomb's [harnesses](../setup/harnesses/README.md). So its table says `service = "harbor"`, and some other keys mean something else:

| Key | For a solver |
| --- | --- |
| `model` | The same as for other agents. Harbor's agent gets the provider's address and key. |
| `harness` | A Harbor agent: its name, such as `terminus-2`, or `package.module:Class`. |
| `reply_timeout_s` | How long it may work on the task, or on each of its steps. A shorter limit of the task holds, unless only some of its steps have one. |
| `options` | Arguments of the Harbor agent. |
| `env`, `pass_env`, `privileged` | An error, because Harbor makes the sandbox, as the task describes it. `[service.harbor]` has [a `pass_env` of its own](#keys). |

`terminus-2` runs on your machine and works in the task's sandbox from there, for which Harbor installs `tmux` in it. Most other Harbor agents, such as `claude-code`, are installed in that sandbox and need the key there, so the solver could read it. With `docker`, the key is then also in the list of processes of your machine while a command of the agent runs.

Harbor passes the [provider](../setup/providers/README.md)'s address to its agent, and some agents want it in a form of their own. `claude-code` adds `/v1` itself, so give it a provider without that part:

```toml
[provider.for-claude]
url = "https://ai-gateway.vercel.sh"
key_env = "AI_GATEWAY_API_KEY"

[agent.solver]
service = "harbor"
harness = "claude-code"
model = "for-claude:your/model"
```

Harbor's `pi`, which is not minicomb's harness of that name, has to know the kind of API: `options = { model_api = "openai-completions" }`.

If the solver should have no network, write `network_mode = "no-network"` under `[agent]` in `task.toml`. Harbor then installs the agent first, and still lets it reach its provider. Under `[environment]`, or with the older `allow_internet = false` there, Harbor can install neither an agent nor `tmux`, so no solver gets a reward, although the task's own solution passes. Agents that write tasks like to switch the network off, so tell yours to leave it on.

## Tasks that a model grades

The tests of a task can ask a model how good the work is, with Harbor's [rewardkit](https://docs.harborframework.com/rewardkit/quick-start). Its judge can use any gateway that has OpenAI's API, such as Vercel's. In a file such as `tests/quality.toml`, name the kind of API first and then the model as the gateway calls it, and write at least one criterion:

```toml
[judge]
judge = "openai/openai/gpt-6.2-sol"
files = ["/app/page.md"]

[[criterion]]
description = "A newcomer can follow page.md."
type = "likert"
points = 5
```

The task's `task.toml` has the address and the key:

```toml
[verifier.env]
OPENAI_BASE_URL = "https://ai-gateway.vercel.sh/v1"
OPENAI_API_KEY = "${AI_GATEWAY_API_KEY}"
```

Harbor only gets that key if you name `AI_GATEWAY_API_KEY` in [`pass_env`](#keys), also when your solver uses the same one. The tests run in the solver's sandbox, so a process that the solver left there may be able to read the key. With `environment_mode = "separate"` under `[verifier]` they get a sandbox of their own. Harbor then copies the solver's work there if you name it at the top of `task.toml`, as in `artifacts = ["/app"]`.

What this judge spends is [in the cost of the run](#cost).

`oracle_passes`, `noop_fails`, `solution_fails` and `pass_rate` all compare the reward with 1, and a judge rarely gives all points, even to good work. So a good solution fails, a bad one is not noticed if it gets 0.9, and every solver seems to fail. For such a task, look at the rewards in `trials.trials`, and write checks of your own. This one says which reward is enough, and one for a wrong solution says which is too much:

```python
@check
async def solution_is_good(ws):
    [trial] = (await solve(ws, None, times=1, allow_fewer=True)).trials
    if (trial.reward or 0) < 0.8:
        yield f"The task's own solution has to get a reward of 0.8, not {trial.reward}. {trial.error or ''}"
```

## Looking into trials

Harbor writes in the record while it works. Its own web page shows every trial, also one that a check such as `oracle_passes` ran, and one of a run that you stopped:

```sh
uvx harbor view records/runs/brave-silver-otter/happy-winter-horse/services/harbor/solver-1/jobs
```

Each call of `solve` or of such a check has a folder of its own in `services/harbor/` of the item. There you see what the solver did step by step, what the tests printed, the task's artifacts, and Harbor's own log. If Modal cannot build a task's image, the trial's `error` has the end of the build log. [The page of the row](../run/cli.md#the-page-of-an-attempt) names the folder of a `solve`.

The steps of a solver appear when its trial has ended. To follow them earlier, add `stream = true` to `environment`. Harbor can do that only with some agents and services, such as `claude-code` on Modal.

## When a run is interrupted

The trials that have ended are kept, and `minicomb resume` runs only the others. This holds after Ctrl-C, a crash, and when the item's machine is lost. Harbor starts all trials of a call again if you changed the address of the solver's provider, its key or one in `pass_env`, if you moved the record, or if Harbor cannot go on with what it left. In a check, such as `oracle_passes`, they always start again.

When only minicomb was killed, its Harbor goes on until its trials have ended, and `show` and `minicomb pause` say that it may still be working. `minicomb resume` waits for it, and uses what it made. But if a key changed, it says so and starts its own trials in a new folder at once, so both Harbors run and cost money.

Keys in Harbor's files are replaced when Harbor has ended. If Harbor was cut off, because you stopped the run or the item failed or ran out of time, a key may be left and nothing tells you. So look for keys then before you pass the record on. After a change of a key, the folder from before stays as it was left, and may hold the old one.

## Cost

The cost of a solver is what Harbor reports, and that of a judge is what rewardkit writes to `verifier/reward-details.json` in the folder of the trial. In a task with steps, that is `steps/<name>/verifier/reward-details.json`. Both mostly come from lists of prices, so they are wrong if [a company behind your provider](../setup/providers/README.md#what-it-costs) asks more or less. For a model that is in none of them, minicomb [estimates the cost](../setup/providers/README.md#what-it-costs) from the tokens. A judge that your tests call in some other way counts only if they write such a file. If `retry` repeated a trial, what was spent before is not counted, because Harbor deletes what it knew about the first try. For a solver, the cost of that `solve` is then unknown.
