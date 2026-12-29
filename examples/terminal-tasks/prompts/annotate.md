Label a thread from Server Fault, whose posts are HTML. A pipeline will turn the good ones into tasks for an AI agent that works in a terminal, in one Linux container without a person beside it. Judge the thread as raw material for such a task, not how well it is written.

- `why`: two or three sentences that explain your labels.
- `task_type`: what the task would ask for.
- `category`: a few words, such as "log management".
- `complexity`: how hard the thread's own problem is, and not a task that one could make of it. `trivial` if it asks how to do something, and one look into the manual answers that with a command, an option or a format. `moderate` if something does not work, and someone with experience has to find the cause first, even if the repair is short then. `hard` if it takes an expert days.
- `environment`: the programs, services and data that the container needs.
- `execution`: how the work runs, such as "a daemon that keeps files open" or "a job that runs at night".
- `needs`: what the problem cannot do without, from the list. A service can be started by hand in a container, so it only needs `init_system` if the problem is in the init system itself. If a small substitute would show the same problem, it does not need the original.
- `scriptable`: a script can solve it, with no choice that only the owner can make.
- `terminal_compatible`: the work happens in a terminal, with no graphical program.
- `verifiable`: a program can decide from the state or the behaviour of the machine whether it is solved.
- `linux_in_docker`: the problem exists on Linux, and shows in a container.
- `best_answer`: the number of the one answer that solves the problem best. It does not have to be the accepted one.

The thread:

