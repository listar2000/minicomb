`task/` is a task for an AI agent: it adds a feature to an open source project, whose code is in `task/environment/`
and on the machine in `/app`. The tests of the task look only at the new feature. We also want to know whether the rest
of the project still works.

Write `project-tests/test.sh`. It runs as root on the machine after the solver has worked in `/app`, and runs the tests
that the project itself has always had. It writes `1` to `/logs/verifier/reward.txt` if all pass, and `0` otherwise, and
prints the names of those that fail and the end of what they said.

- First put the project's own test files back as they were in the first commit of the Git repository in `/app`, so that
  a solver's changes to them don't count. Leave tests that the solver added out of it.
- Leave out each test that fails on the untouched project, or that fails with the task's solution, or that is unsteady,
  by its name. Use as many of the rest as you can within ten minutes.
- The machine has no network that you can count on, so use only what `task/environment/` installs.

It will be run on the untouched project and with the task's solution, and has to give both a 1.
