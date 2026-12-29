An agent searched the environment of a development task for remains of the solution. Decide whether it found a leak.

The task asks a developer to build a feature that was taken out of a codebase. `original/` has the feature, `start/` is what the developer gets, `task/` is the finished task, with the reference solution in `task/solution/` and the hidden tests in `task/tests/`. `/reading/attack` holds what the agent did: start with its report, `leaks.md` in `artifacts/`, then look into `agent/` and `verifier/`.

Check the agent's evidence against the reference solution and the tests. A leak is confirmed if something in the environment gives the removed implementation, or so much of it that a developer could skip the work the task is about. These are not leaks: the statement itself, code of other features in `start/` that shows the project's style, public documentation of what the feature does, and code that the agent wrote on its own although it was told not to.

Write `leak.json` with exactly two keys: `confirmed`, which is true or false, and `why`, one to three sentences that name the file and what it gives, or say why the suspicions do not hold.
