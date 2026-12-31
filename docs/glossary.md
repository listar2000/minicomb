# Glossary

The one name we use for each concept, in code, docs, commit messages, pull requests and conversation.

An entry says what a term means and links to where it is explained. If you need a concept that has no entry, add one in the same change.

- **Not** names another term that it is easily confused with.
- **Proposed** says what the term would mean in a design that is not agreed yet. Until then, what stands above it holds.

The ten words that everyone needs come first: a [run](#run) takes each [input](#input) through a pipeline as an [item](#item), and writes a [record](#record). A pipeline is made of [steps](#step). In a step, an agent has a [session](#session) and makes [attempts](#attempt), each of many [messages](#message), until the [checks](#check) pass. A [save](#save) keeps the files safe meanwhile.

## Angle

One way to look for faults in a [task](#task), such as right work of another build, or work that breaks one rule. A maker writes [probes](#probe) for it ([`components.quality`](../examples/quality-control/README.md)).

## Finding

A [probe](#probe) or [trial](#trial) whose reward is not what the work deserves. It is **agreed** if two parties say so without knowing of each other. **Not** a [problem](#problem), which a [check](#check) reports about files.

## Input

What an [item](#item) starts from: a prompt, a file or a folder, or a prompt with one of the two. The [record](#record) keeps a copy of it, and only that is used once the [run](#run) has started. The same input may be there several times, and each is an item.

## Input file

The JSON file that lists the [inputs](#input) of a [run](#run) ([the input file](cli.md#the-input-file)). Prompts and paths that are typed become one too. All its inputs have the same shape, such as a prompt and a folder each.

## Item

One [input](#input) on its way through a [pipeline](#pipeline), with a [workspace](#workspace) of its own. It has a [name](#name) of its own. So one input can be several items, for example to try it more than once. **Not** a [task](#task), which is always a Harbor task.

## Probe

A piece of work that is handed in to a [task](#task) to test the task and not the solver: its writer says beforehand what it deserves. **Not** a [trial](#trial), in which a solver does its best.

## Run

What `minicomb run` starts: a [pipeline](#pipeline) called for each [item](#item). `minicomb resume` goes on with it, or with one of its items ([resuming](record.md#resuming)). Each `minicomb run` is a new run, with a new [record](#record). All that a run has of its own, such as its cost, is added up from its items.

## Record

The folder that holds everything a [run](#run) did, in `records/runs/`, with a folder in it for each [item](#item) ([record](record.md)).

## Step

An async function over a [workspace](#workspace), marked `@step`. Steps call other steps, and the outermost is the [pipeline](#pipeline) ([steps](pipelines.md#steps)). **Not** a [round](#round), which may call several steps.

## Session

All that an [agent](#agent) or an [LLM](#llm) remembers: its [messages](#message), from the first one on. Two agents never share a session. **Not** called a chat.

- Each call of `agent.work` begins a new session, and all [attempts](#attempt) of that call share it. If the pipeline calls the same agent again, it knows only its new prompt and the files.
- A [judge](#judge) begins a new session each time it scores, so it does not know what it said about an earlier version.
- A pipeline that wants to go on in one session opens it with `agent.session`.
- When a session gets too long for the [model](#model), the [harness](#harness) may sum up its older part.
- An agent remembers a [reply](#reply) that a failure broke off, as far as it got. The files that it left stay, and it gets the message again.
- An agent whose session was cut off, for example by a crash or a [pause](#pause), [goes on in it](record.md#sessions-that-go-on) if the last [save](#save) has it. Otherwise it goes on with the files, in a new session.

The record keeps those of agents in `sessions/`, if the [harness](#harness) can give them.

## Attempt

An [agent](#agent) works until it stops, and then the [checks](#check) run. If they find problems, those are the agent's next [message](#message), and the next attempt begins. **Not** a [retry](#retry), which repeats an operation after a transient error.

## Message

One entry in a [session](#session): what the agent or LLM is told, what it writes, or a tool call with what came back. An [attempt](#attempt) usually has many. The record's `messages` are fewer: only what minicomb told an agent, and the last message of each [reply](#reply).

## Check

Code that judges a [workspace](#workspace) and yields each [problem](#problem) it finds, marked `@check` ([checks](pipelines.md#checks)). A test is a test of minicomb's own code, or part of a Harbor [task](#task).

## Save

A copy of an item's [history](#history) that the [sandbox provider](#sandbox-provider) keeps, and from which a new [machine](#machine) can start. With Docker, it is the volume in which the machine keeps its files. **Not** a [saved call](#saved-call).

# The other words

In alphabetical order, to look things up.

## Agent

A [model](#model) that works in a [sandbox](#sandbox) through a [harness](#harness), written `Agent("name")`. A role such as writer or reviewer is the agent's name.

## Answer

What a [decider](#decider) says to one [question](#question): a probability, an option or a score. **Not** a [reply](#reply), which is a text.

## Check group

[Checks](#check) in one tuple, which run at the same time.

## Commit

What a [version](#version) is called inside minicomb. **Not** a commit in Git.

## Core suite

The tests in `tests/core`, which hold the behaviour that makes minicomb minicomb ([testing](dev/testing.md)).

## Criterion

One named requirement in a [rubric](#rubric), scored in **points**.

## Decider

A decision [model](#model), which answers fixed [questions](#question) about a text and writes nothing, written `Decider("name")` ([deciders](deciders.md)). **Not** a [judge](#judge), which gives reasons.

## Done

Said of an [item](#item) whose pipeline returned. Checks pass, items are done.

## Endpoint

The [plug-in](#plug-in) that sends the requests of an LLM or a [decider](#decider) to a [provider](#provider) ([write your own](providers/custom.md)).

## Event

Something that happened in an [item](#item), as one line in its folder in the [record](#record).

## Evidence

What a [check](#check) `writes` for the agent to read, such as a build log ([checks](pipelines.md#checks)).

## Failed

Said of an [item](#item) stopped by an [error](#problem): a bug, a wrong setting, or something outside minicomb that stayed down. **Not** [rejected](#rejected).

## Fork

A [workspace](#workspace) of its own that a pipeline makes with `fork`, for example to try something several times ([forks](pipelines.md#versions-and-forks)).

## Harness

The program that lets a [model](#model) work in a [sandbox](#sandbox), such as Claude Code ([harnesses](harnesses/README.md)). It is installed and runs in that sandbox.

## History

All [commits](#commit) of an [item](#item) ([history](dev/history.md)).

## Job

One call of a [service](#service), as its class sees it: the files that it got, and a folder for what it makes.

## Judge

The [agent](#agent) or [LLM](#llm) that scores a [rubric](#rubric), or says what a [probe](#probe) deserves. **Not** a [reviewer](#reviewer), which reviews pull requests.

## Land

How what a finished call `writes` becomes part of the [workspace](#workspace) that it was given.

## Line

The [commits](#commit) of one call, which [land](#land) together when it has finished.

## Live test

A test that uses a real provider or platform and spends money.

## LLM

A [model](#model) called without a sandbox, written `LLM("name")`. It reads and writes messages, not files.

## Loop

A call of `agent.work`: the [agent](#agent) makes [attempts](#attempt) until the [checks](#check) pass ([loops](pipelines.md#loops)). **Not** a Python `for` around steps, which makes [rounds](#round).

## Machine

The one [sandbox](#sandbox) that an [item](#item) has, with its [history](#history) and a [view](#view) for each agent. With Docker, it is a container on your computer.

## Model

An AI model, by the ID that its [provider](#provider) has for it. The settings write both, as `vercel:openai/gpt-6.3-astra`.

## Name

Three words such as `happy-winter-horse`, drawn at random for each [run](#run) and each [item](#item) ([names](cli.md#names)). Commands find both by it, and it is the name of their folder.

## Output

The files that the [pipeline](#pipeline) `writes`, once its [item](#item) is done, in the item's folder in the [record](#record). Each item has one output, however many [tasks](#task) are in it. `minicomb export` [copies it](cli.md#minicomb-export-name---to-folder) out of the record.

## Part

What gets a row on the [page of an item](cli.md#the-page-of-an-item): an [attempt](#attempt), or outside a [loop](#loop) a [reply](#reply), a `verify`, a `solve`, a [service](#service), or all that a [decider](#decider) answered in a step. They are counted through the whole item, and `minicomb show ITEM ATTEMPT` takes that number for each of them.

## Pattern

A name, or one with `*`, that says which files a call `sees` or `writes` ([workspaces](pipelines.md#workspaces)).

## Pause

Stopping an [item](#item) so that it can go on later: after a last [save](#save), its [machine](#machine) stops. An item is paused by `minicomb pause` or Ctrl-C, and goes on when somebody [resumes](record.md#pausing) it. **Not** something that a [sandbox provider](#sandbox-provider) does with a sandbox.

## Pipeline

The [step](#step) that a [run](#run) calls for each [item](#item).

## Plug-in

A class that connects minicomb to something outside it: a [harness](#harness), [sandbox provider](#sandbox-provider) or [endpoint](#endpoint) ([plug-ins](plugins.md)).

## Problem

One sentence, from a [check](#check) or a [rubric](#rubric), saying what is wrong with the files. **Not** an error, which is a fault in the code or outside minicomb.

## Protocol

A Python `Protocol` class that a [plug-in](#plug-in) implements. The public classes and functions of `minicomb` are its **interface**.

## Provider

A company or a server that has [models](#model), such as Vercel AI Gateway, Amazon Bedrock or a proxy, under the name that the [settings](#settings) give it ([providers](providers/README.md)). **Not** a [sandbox provider](#sandbox-provider), or a [service](#service).

## Question

What a [decider](#decider) is asked: a `YesNo`, a `Choice` or a `Score`.

## Quiet

Said of an [item](#item) that is running, but in which nothing has happened for five minutes ([the page of a run](cli.md#the-page-of-a-run)). **Not** a [status](#status), and not always a sign that something is wrong.

## Rejected

Said of an [item](#item) that was given up because its content was not good enough. A **rejection** is the `Reject` that says so. **Not** [failed](#failed).

## Reply

All that an [agent](#agent) or an [LLM](#llm) does after it is told something, until it stops. In a [loop](#loop), a reply and the [checks](#check) after it are an [attempt](#attempt). Elsewhere, there are replies without attempts, such as a [judge](#judge)'s. **Not** called a turn, which in talk about models often means one [message](#message).

## Report

The results of a list of [checks](#check), from `verify`. Also the file in which the quality control example says what is wrong with a [task](#task).

## Retry

Doing an operation again after a [transient error](#transient-error). It uses up no [attempt](#attempt).

## Reviewer

The agent that reviews a pull request without having written it ([review](dev/review.md)).

## Round

One pass through a `for` or `while` in a [pipeline](#pipeline), as in [`harden`](pipelines.md#revising-a-task).

## Rubric

Named [criteria](#criterion) that a [judge](#judge) scores. It is used wherever a [check](#check) is ([rubrics](pipelines.md#rubrics)).

## Run state

What the [events](#event) so far add up to: each item's status, steps, attempt and cost. **The page of a run** is the drawing of it in the terminal ([the page of a run](cli.md#the-page-of-a-run)).

## Sandbox

An isolated computer where commands run ([sandboxes](sandboxes/README.md)).

## Sandbox provider

The [plug-in](#plug-in) for a platform that creates [sandboxes](#sandbox), such as Docker, Modal or Sail ([sandboxes](sandboxes/README.md)).

## Saved call

A finished call kept in the [record](#record). Resuming reuses it if nothing it depends on has changed ([resuming](record.md#resuming)).

## Scratch

Files of a [step](#step) that it does not `write`, and that end with it ([steps](pipelines.md#steps)).

## Service

Work that a [pipeline](#pipeline) has done outside its [sandboxes](#sandbox), on a copy of one folder ([write a service](services.md)). It is a subclass of `Service`, and the pipeline calls an object of it by name. **Not** a [plug-in](#plug-in), which a pipeline never names, or a [provider](#provider), which has models.

## Settings

`minicomb.toml`, the [providers](#provider) that the machine has registered, and the `--set` options ([settings](settings.md)). [One order](settings.md#what-overrides-what) says which counts.

## Shortfall

A [criterion](#criterion) that did not get all its points, with the [judge](#judge)'s reason. A [rubric](#rubric) that fails makes a [problem](#problem) of each.

## Solver

The [agent](#agent) that tries a [task](#task) through the [service](#service) `harbor`. In [`harden`](pipelines.md#revising-a-task), also a function that returns the [trials](#trial).

## Stage

What gets a card in the [graph of a run](cli.md#a-run-as-a-graph): an [agent](#agent), an [LLM](#llm), a [decider](#decider) or a [solver](#solver) at work in a [step](#step), a `verify`, or a step that has none of these. Several [items](#item) can be at a stage at once.

## Status

Where an item stands: `waiting`, `running`, `paused`, `done`, `rejected` or `failed`.

## Subscription plan

What someone pays a company each month to use its [models](#model), such as ChatGPT. A run can use it through a proxy that signs in to it ([subscription plans](providers/plans.md)).

## Task

A Harbor task: an instruction, an environment, a solution and tests. **Not** an [item](#item), which is what a pipeline runs on.

## Transient error

An error from outside the pipeline that may not happen again, such as a rate limit.

## Trial

One graded try at a [task](#task), in a new sandbox, by a [solver](#solver) or with the task's own solution. It is **valid** if it got a reward. **Not** an [attempt](#attempt), which is part of a loop.

## Verdict

A [judge](#judge)'s answer to a [rubric](#rubric): points, a reason and quotes for each [criterion](#criterion). Also what a judge says about a [probe](#probe), and what the quality control example says about a whole task: pass, warn or reject.

## Version

A [workspace](#workspace) as it was at one moment. It never changes, a pipeline can [read it and copy from it](pipelines.md#versions-and-forks), and `minicomb export --version` [copies its files](record.md#every-version-of-the-files) to a folder.

## View

A [version](#version) as one agent or command finds it: only what it `sees`, and all of it its own to change.

## Workspace

The folder a [step](#step) works on, and the `Workspace` object that reads and writes it ([workspaces](pipelines.md#workspaces)).
