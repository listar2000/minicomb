<!-- Adapted from the prompts of SETA (github.com/camel-ai/seta, datasynth/seed2synth_pipeline/agents/seed2idea_prompts), Apache License 2.0. Shortened and changed. -->

Turn the question in `seed.md` into the specification of a realistic terminal task, and write it to `spec.md`. Somebody else will build the task from your specification alone, and an AI agent will solve it in a terminal.

## What to aim for

1. **Keep the core.** The task exercises the same ability as the thread: the same kind of cause, and the same understanding to repair it.
2. **Make it a real situation.** A small team's machine, with its own names, users, configuration, logs and data that agree with each other. Someone there has a problem and asks for help.
3. **Need several steps.** At least five that are not trivial: look around, find out, repair, and check. The thread is public, so its answer alone must not be enough. Give the cause a different shape here, and add one or two more that belong to the same story and show only when the first is gone. They sit in different places, so that no single edit of one file solves the task. The accepted answer stays a right repair for its part, unless the specification has a reason against it that one can find on the machine. Do not add unrelated chores.
4. **Be hard where reading does not reach.** A capable agent will try the finished task several times, and a task that it always solves is thrown away. It prints every script, setting and note in its first minute. So a fault that one can see in a few lines is found at once, also when it shows only on the second run or after a restart. Put the difficulty into what data and records say, into how a real program behaves, and into damage that has to be put right from evidence.
5. **A clean rewrite of the scripts must not be enough.** Some of the damage is in data or in a state that cannot be made again from the input: a ledger, rows that people corrected by hand, a process that is running.
6. **Let records show the rules.** Notes say what a team writes down: names, how to start things, what was agreed. When a rule belongs to a fault, keep it out of the notes and let a record show it, such as an old invoice, a mail, or a day that was put right last year. Then a careful person can still find it, and the task stays fair.
7. **Look broken, not planted.** Each fault is one that a competent person could have left behind.
8. **Have an outcome that a program can check,** by using the system, and that every right solution reaches, whatever way it takes.

## The machine

- One container, Ubuntu 24.04, 2 CPUs, 4 GB of memory, no GPU. Everything runs as root unless a program switches the user. Image below 1 GB, build below 5 minutes.
- There is no init system, and nothing starts by itself. A daemon runs when somebody starts it, for example with `service nginx start` or by its own command. The kernel cannot be changed, and there is one machine only. The platform writes `/etc/hosts`, `/etc/hostname` and `/etc/resolv.conf` itself, so nothing in the task can depend on them.
- The solver has a network to install packages, but the problem, its data and its services are all in the container. The tests need no network.
- If the thread needs something heavy or something that belongs to a company, take a small real program that shows the same problem.

## The format of `spec.md`

```markdown
# <a short title>

## Task
One sentence: what the solver has to achieve.

## For the solver
**Situation and goal**: what is wrong or missing, as it shows from the outside. No cause, no command, no value to set.
**Where to start**: commands, scripts, services and paths that the solver may know from the beginning.
**Input and output**: the format of what goes in and what has to come out, as exactly as a checker needs it.
**Done when**: what can be observed when it is solved.
**Limits**: what must keep working, and what must not be changed.

## For the builder
**Causes**: each fault, why it is there, and how it shows.
**Order**: which one hides which.
**A careless repair**: what a hasty person would do, and what is still wrong after it.

## Environment
Packages, users, files with their content or how to make them, services and how each is started.

## Steps
A numbered list of what a solver has to do.

## Tests
Five to ten, each with what it observes, how, and which wrong solution it catches. Include one with fresh input that the solver has not seen.

## Difficulty
easy, medium or hard, and why.
```

What stands under "For the solver" becomes the instruction. So everything that a test demands has to follow from it or from what one finds on the machine, such as its records, and it must not say what the builder's part says. Name what people need, not the traps.
