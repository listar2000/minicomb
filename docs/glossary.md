# Glossary

The one name we use for each concept, in code, docs, commit messages, pull requests and conversation.

An entry says what a term means and links to where it is explained. **Not** lists words to avoid for that thing. If you need a concept that has no entry, add one in the same change.

## Writing a pipeline

### Pipeline

The [step](#step) that a [run](#run) calls for each [item](#item). **Not** workflow, flow, graph.

### Step

An async function over a [workspace](#workspace), marked `@step`. Steps call other steps ([steps](pipelines.md#steps)). **Not** stage, phase, node, transform, job.

### Workspace

The folder a [step](#step) works on, and the `Workspace` object that reads and writes it ([workspaces](pipelines.md#workspaces)). **Not** artifact, directory, filesystem.

### Pattern

A file name, a folder name ending in `/`, or a glob, that names files in a [workspace](#workspace).

### Private copy

The copy of the [workspace](#workspace) that a [step](#step), a [loop](#loop) or a [check](#check) works on. A step's or loop's copy replaces the workspace only if the call finishes.

### Fork

A separate copy of a [workspace](#workspace) that a pipeline makes with `fork`, for example to try something several times. `adopt` takes files back from one.

### Agent

A [model](#model) that works in a [sandbox](#sandbox) through a [harness](#harness), written `Agent("name")`. **Not** worker, author. A role such as writer or reviewer is the agent's name.

### LLM

A [model](#model) called without a sandbox, written `LLM("name")`. It reads and writes messages, not files.

### Loop

A call of `agent.work`: the [agent](#agent) takes [turns](#turn) until the [checks](#check) pass ([loops](pipelines.md#loops)). A Python `for` around steps is a **round**, not a loop.

### Attempt

One [turn](#turn) in a [loop](#loop) and the [checks](#check) that follow it. **Not** try, iteration. See [retry](#retry), which is different.

### Round

One pass through a `for` or `while` that a [pipeline](#pipeline) writes itself, such as judge, then revise.

### Chat

A conversation with an [agent](#agent) or an [LLM](#llm), which remembers its earlier [turns](#turn). **Not** session, thread.

### Turn

One message to an [agent](#agent), and everything it does until it stops.

### Check

Code that judges a [workspace](#workspace) and yields each [problem](#problem) it finds, marked `@check` ([checks](pipelines.md#checks)). **Not** constraint, validator, gate, test. A test is a test of minicomb's own code, or part of a Harbor [task](#task).

### Check group

[Checks](#check) in one tuple, which run at the same time.

### Problem

One sentence, from a [check](#check) or a [rubric](#rubric), saying what is wrong with the files. **Not** feedback, finding, violation, issue. An error is a fault in code or a service, not in the files.

### Rubric

Named [criteria](#criterion) that a [judge](#judge) scores. It is used wherever a [check](#check) is ([rubrics](pipelines.md#rubrics)).

### Criterion

One named requirement in a [rubric](#rubric), scored in **points**.

### Verdict

A [judge](#judge)'s answer to a [rubric](#rubric): points, a reason and quotes for each [criterion](#criterion).

### Judge

The [agent](#agent) or [LLM](#llm) that scores a [rubric](#rubric). **Not** reviewer, which is who reviews a pull request.

### Evidence

Files a [check](#check) writes for the agent to read, such as a build log.

### Report

The results of a list of [checks](#check), from `verify`.

## Running it

### Run

One use of a [record](#record) by `minicomb run`: a [pipeline](#pipeline) called for each [item](#item). Using the same record again resumes the run.

### Item

One unit of input: a folder, copied to become a [workspace](#workspace). Its folder's name is its ID. **Not** task, sample, seed, input.

### Status

Where an item stands: `waiting`, `running`, `done`, `rejected` or `failed`.

### Done

Said of an [item](#item) whose pipeline returned. **Not** passed, succeeded, accepted. Checks pass, items are done.

### Rejected

Said of an [item](#item) that was given up because its content was not good enough. A **rejection** is the `Reject` that says so. **Not** failed.

### Failed

Said of an [item](#item) stopped by an [error](#problem): a bug, a wrong setting, or a service that stayed down. **Not** rejected.

### Retry

Doing an operation again after a [transient error](#transient-error). It uses up no [attempt](#attempt).

### Transient error

An error from outside the pipeline that may not happen again, such as a rate limit.

### Record

The folder that holds everything a [run](#run) did ([record](record.md)). **Not** dataset, log, output folder.

### Saved call

A finished call kept in the [record](#record). Resuming reuses it if nothing it depends on has changed ([resuming](record.md#resuming)). **Not** cache, checkpoint.

### Event

Something that happened in a [run](#run), as one line in the [record](#record).

### Run state

What the [events](#event) so far add up to: each item's status, steps, attempt and cost. **Display** is the drawing of it in the terminal.

## Plugging things in

### Settings

`minicomb.toml`, and the `--set` options that override it ([settings](settings.md)). **Not** config, profile.

### Plug-in

A class that connects minicomb to something outside it: a [harness](#harness), [sandbox provider](#sandbox-provider), [endpoint](#endpoint) or [trial runner](#trial-runner) ([plug-ins](plugins.md)).

### Harness

The program that lets a [model](#model) work in a [sandbox](#sandbox), such as Claude Code. **Not** agent, runtime.

### Sandbox

An isolated machine where commands run. **Not** container, box, environment.

### Sandbox provider

The [plug-in](#plug-in) for a platform that creates [sandboxes](#sandbox), such as Docker or Modal. **Not** backend, venue. Not "provider" alone.

### Model

An AI model, by the ID its [endpoint](#endpoint) uses.

### Endpoint

A service that answers completion requests, such as OpenRouter. **Not** gateway, model provider, API.

### Trial runner

The [plug-in](#plug-in) that runs [trials](#trial).

## Harbor tasks

### Task

A Harbor task: an instruction, an environment, a solution and tests. **Not** for an [item](#item) or a piece of work.

### Solver

The [agent](#agent) that tries a [task](#task).

### Trial

One graded try at a [task](#task), in a new sandbox, by a [solver](#solver) or with the task's own solution. It is **valid** if it got a reward. **Not** attempt, run, probe.

## Building minicomb

### Protocol

A Python `Protocol` class that a [plug-in](#plug-in) implements. The public classes and functions of `minicomb` are its **interface**.

### Core suite

The tests in `tests/core`, written before the code. Their pass percentage is our **progress** ([testing](dev/testing.md)).

### Live test

A test that uses a real service and spends money.

### Piece

A part of the implementation that one agent builds ([plan](dev/plan.md)).

### Reviewer

The agent that reviews a pull request without having written it ([review](dev/review.md)).

### Port

A pipeline rewritten for minicomb from another framework. It keeps the steps and conditions, not the code.
