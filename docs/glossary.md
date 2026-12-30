# Glossary

The one name we use for each concept, in code, docs, commit messages, pull requests and conversation.

An entry says what a term means and links to where it is explained. **Not** names another term that it is easily confused with. If you need a concept that has no entry, add one in the same change. Entries are in alphabetical order.

## Agent

A [model](#model) that works in a [sandbox](#sandbox) through a [harness](#harness), written `Agent("name")`. A role such as writer or reviewer is the agent's name.

## Attempt

One [turn](#turn) in a [loop](#loop) and the [checks](#check) that follow it. **Not** a [retry](#retry), which repeats an operation after a transient error.

## Chat

A conversation with an [agent](#agent) or an [LLM](#llm), which remembers its earlier [turns](#turn).

## Check

Code that judges a [workspace](#workspace) and yields each [problem](#problem) it finds, marked `@check` ([checks](pipelines.md#checks)). A test is a test of minicomb's own code, or part of a Harbor [task](#task).

## Check group

[Checks](#check) in one tuple, which run at the same time.

## Commit

The files of an [item](#item) at one moment, under an ID. It never changes ([history](dev/history.md)). A pipeline's author meets it as a [version](#version). **Not** a commit in Git.

## Core suite

The tests in `tests/core`, which hold the behaviour that makes minicomb minicomb ([testing](dev/testing.md)).

## Criterion

One named requirement in a [rubric](#rubric), scored in **points**.

## Done

Said of an [item](#item) whose pipeline returned. Checks pass, items are done.

## Endpoint

The [plug-in](#plug-in) that sends an LLM's requests to a [provider](#provider) ([write your own](providers/custom.md)).

## Event

Something that happened in a [run](#run), as one line in the [record](#record).

## Evidence

What a [check](#check) `writes` for the agent to read, such as a build log ([checks](pipelines.md#checks)).

## Failed

Said of an [item](#item) stopped by an [error](#problem): a bug, a wrong setting, or a service that stayed down. **Not** [rejected](#rejected).

## Fork

A [workspace](#workspace) of its own that a pipeline makes with `fork`, for example to try something several times. Nothing in it reaches the first one unless the pipeline copies it ([forks](pipelines.md#versions-and-forks)).

## Harness

The program that lets a [model](#model) work in a [sandbox](#sandbox), such as Claude Code ([harnesses](harnesses/README.md)). It is installed and runs in that sandbox.

## History

All [commits](#commit) of an [item](#item). Resuming a run, going back to a [version](#version) and showing what happened all read it ([history](dev/history.md)).

## Item

One unit of input: a folder, copied to become a [workspace](#workspace). Its folder's name is its ID. **Not** a [task](#task), which is always a Harbor task.

## Judge

The [agent](#agent) or [LLM](#llm) that scores a [rubric](#rubric). **Not** a [reviewer](#reviewer), which reviews pull requests.

## Land

What the changes of a finished call do when they become part of the [workspace](#workspace) that the call was given.

## Line

Where one call works: [commits](#commit) one after the other, which [land](#land) together when the call has finished.

## Live test

A test that uses a real service and spends money.

## LLM

A [model](#model) called without a sandbox, written `LLM("name")`. It reads and writes messages, not files.

## Loop

A call of `agent.work`: the [agent](#agent) takes [turns](#turn) until the [checks](#check) pass ([loops](pipelines.md#loops)). **Not** a Python `for` around steps, which makes [rounds](#round).

## Machine

The [sandbox](#sandbox) that holds the [history](#history) of an [item](#item), and in which its agents work, each in a [view](#view) of its own. With a [sandbox provider](#sandbox-provider) that cannot do this, such as Docker, each view is a sandbox, and the history is in the [record](#record).

## Model

An AI model, by the ID that its [provider](#provider) has for it. The settings write both, as `vercel:openai/gpt-6.3-astra`.

## Part

What gets a row on the [page of an item](cli.md#the-page-of-an-item): an [attempt](#attempt), or outside a [loop](#loop) a [turn](#turn), a `verify` or a `solve`. They are counted through the whole item, and `minicomb show RECORD ITEM ATTEMPT` takes that number for each of them.

## Pattern

What says which files a call `sees` or `writes`: a name of a file or a folder, or one with `*`. With `!` in front, it leaves something out ([workspaces](pipelines.md#workspaces)).

## Pipeline

The [step](#step) that a [run](#run) calls for each [item](#item).

## Plug-in

A class that connects minicomb to something outside it: a [harness](#harness), [sandbox provider](#sandbox-provider), [endpoint](#endpoint) or [trial runner](#trial-runner) ([plug-ins](plugins.md)).

## Problem

One sentence, from a [check](#check) or a [rubric](#rubric), saying what is wrong with the files. **Not** an error, which is a fault in code or a service.

## Protocol

A Python `Protocol` class that a [plug-in](#plug-in) implements. The public classes and functions of `minicomb` are its **interface**.

## Provider

A service that has [models](#model), such as Vercel AI Gateway, Amazon Bedrock or a proxy, under the name that the [settings](#settings) give it ([providers](providers/README.md)). **Not** a [sandbox provider](#sandbox-provider).

## Quiet

Said of an [item](#item) that is running, but in which nothing has happened for five minutes ([the page of a run](cli.md#the-page-of-a-run)). **Not** a [status](#status), and not always a sign that something is wrong.

## Record

The folder that holds everything a [run](#run) did ([record](record.md)).

## Rejected

Said of an [item](#item) that was given up because its content was not good enough. A **rejection** is the `Reject` that says so. **Not** [failed](#failed).

## Report

The results of a list of [checks](#check), from `verify`.

## Results

The files that the [pipeline](#pipeline) `writes`, for each [item](#item) that is done, in one folder of the [record](#record).

## Retry

Doing an operation again after a [transient error](#transient-error). It uses up no [attempt](#attempt).

## Reviewer

The agent that reviews a pull request without having written it ([review](dev/review.md)).

## Round

One pass through a `for` or `while` that a [pipeline](#pipeline) writes itself, such as judge, then revise.

## Rubric

Named [criteria](#criterion) that a [judge](#judge) scores. It is used wherever a [check](#check) is ([rubrics](pipelines.md#rubrics)).

## Run

One use of a [record](#record) by `minicomb run`: a [pipeline](#pipeline) called for each [item](#item). Using the same record again resumes the run.

## Run state

What the [events](#event) so far add up to: each item's status, steps, attempt and cost. **The page of a run** is the drawing of it in the terminal ([the page of a run](cli.md#the-page-of-a-run)).

## Sandbox

An isolated computer where commands run ([sandboxes](sandboxes/README.md)).

## Sandbox provider

The [plug-in](#plug-in) for a platform that creates [sandboxes](#sandbox), such as Docker, Modal or Sail ([sandboxes](sandboxes/README.md)).

## Save

A copy of an item's [history](#history) that the [sandbox provider](#sandbox-provider) keeps, and from which a new [machine](#machine) can start. **Not** a [saved call](#saved-call).

## Saved call

A finished call kept in the [record](#record). Resuming reuses it if nothing it depends on has changed ([resuming](record.md#resuming)).

## Scratch

Files that a [step](#step) or its agents make and that the step does not `write`. They end with it ([steps](pipelines.md#steps)).

## Session

Everything in a [chat](#chat) with an [agent](#agent), also its reasoning, its commands and what they printed, as the [harness](#harness) keeps it ([record](record.md)).

## Settings

`minicomb.toml`, the [providers](#provider) that the machine has registered, and the `--set` options ([settings](settings.md)). [One order](settings.md#what-overrides-what) says which counts.

## Shortfall

A [criterion](#criterion) that did not get all its points, with the [judge](#judge)'s reason. A [rubric](#rubric) that fails makes a [problem](#problem) of each.

## Solver

The [agent](#agent) that tries a [task](#task).

## Stage

What gets a card in the [graph of a run](cli.md#a-run-as-a-graph): an [agent](#agent), an [LLM](#llm) or a [solver](#solver) at work in a [step](#step), a `verify`, or a step that has none of these. Several [items](#item) can be at a stage at once.

## Status

Where an item stands: `waiting`, `running`, `done`, `rejected` or `failed`.

## Step

An async function over a [workspace](#workspace), marked `@step`. Steps call other steps ([steps](pipelines.md#steps)). **Not** a [round](#round), which may call several steps.

## Subscription plan

What someone pays a company each month to use its [models](#model), such as ChatGPT. A run can use it through a proxy that signs in to it ([subscription plans](providers/plans.md)).

## Task

A Harbor task: an instruction, an environment, a solution and tests. **Not** an [item](#item), which is what a pipeline runs on.

## Transient error

An error from outside the pipeline that may not happen again, such as a rate limit.

## Trial

One graded try at a [task](#task), in a new sandbox, by a [solver](#solver) or with the task's own solution. It is **valid** if it got a reward. **Not** an [attempt](#attempt), which is part of a loop.

## Trial runner

The [plug-in](#plug-in) that runs [trials](#trial).

## Turn

One message to an [agent](#agent), and everything it does until it stops.

## Verdict

A [judge](#judge)'s answer to a [rubric](#rubric): points, a reason and quotes for each [criterion](#criterion).

## Version

A [workspace](#workspace) as it was at one moment: what `ws.version` gives, and what a [rejection](#rejected) of a [loop](#loop) carries. It can be read, compared and copied from, and never changes ([versions](pipelines.md#versions-and-forks)). `minicomb fetch` [brings its files here](record.md#getting-the-files-of-a-version).

## View

A [commit](#commit) as one agent or command finds it: only what it `sees`, and all of it its own to change. What it `writes` becomes the next commit.

## Workspace

The folder a [step](#step) works on, and the `Workspace` object that reads and writes it ([workspaces](pipelines.md#workspaces)).
