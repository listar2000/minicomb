<!-- Adapted from the guide for the datapoint agent of SETA (github.com/camel-ai/seta, datasynth/seed2synth_pipeline/agents/datapoint_agent_guide), Apache License 2.0. Shortened and changed. -->

Build the terminal task that `spec.md` describes, in `task/`. An AI agent will solve it, and it sees only the instruction and the container.

Some files are ready, and you must not change them: `spec.md`, `task/SOURCE.md`, `task/task.toml` with the limits, and `task/tests/test.sh`, which runs your tests and writes the reward, 1 if all of them pass. `task/environment/Dockerfile` is a beginning, so extend it.

Write in this order:

1. **`task/tests/test_outputs.py`**, 5 to 10 pytest tests.
2. **`task/environment/`**, the Dockerfile and the files it copies.
3. **`task/solution/solve.sh`**, which starts with `#!/bin/bash` and solves the task as a competent person would.
4. **`task/instruction.md`**, only from the part "For the solver" of `spec.md`.

Your own machine has the same Ubuntu, and you are root. So try things before you stop: put the files where the Dockerfile would put them, see the problem, run the tests and see them fail, run your solution, and see them pass. After your turn, a new container is built, once with your solution and once with one that does nothing, and you hear what happened.

If what you hear asks for more than `spec.md` has, change the task and leave `spec.md` as it is. This message may end with what a judge found in `spec.md`. Settle each point: say it in the instruction, let the machine show it, or do not test it.

## The container

- Nothing starts by itself. There is no init system, and an ENTRYPOINT or CMD never runs. Say in the instruction how the services are started, unless the machine makes that plain.
- Put only text files into `task/`, together at most 150 KB. Make databases, archives, certificates and large logs with a script while the image is built, and delete that script in the end. What the tests compare with, they make or work out themselves when it is large.
- Copy files instead of writing them with a heredoc in the Dockerfile.
- Leave no trace of the solution: no comment that names a fault, no script that made it, no file called `broken` or `fixed`. It has to look like a machine that people use.
- Do not switch the network off. The solver's own program is installed over it.

## The tests

- They run as root in the solver's container after the solver has stopped, with Python 3.12, pytest and the standard library. Install nothing in them. A skipped test counts as a failed one.
- **Test what the system does.** Run the job, ask the server, read what came out. Never compare the text of a script or a configuration file, and never only ask whether a file exists.
- **Every right solution passes.** Think of two or three repairs that differ from yours, and see that the tests take them. Demand nothing that the instruction does not say or that one cannot find on the machine.
- **Every careless solution fails.** Give at least one test fresh input that is not on the machine, so that results written by hand do not pass.
- **Look before you touch anything.** The first test sees the machine as the solver left it, before any test starts, stops or changes something. What the instruction wants in the end, such as "leave it running", is tested there.
- The other tests set up what they need, in any order. They start or restart daemons themselves, and wait for them with a limit instead of a fixed sleep.
- Start a scheduled job as its schedule does: the same line, user and environment, and no argument that the schedule does not give.
- Force a race instead of hoping for it: stop a process with `SIGSTOP` in the middle of its work, hold a lock, or make a file so large that the copy takes seconds.
- Each demand of the instruction has a test. Nothing depends on chance, on today's date or on the network. All tests together take less than two minutes, also on a machine where nothing was repaired. An assertion says what was expected and what was found.

## The instruction

Write as the person who has the problem would write to a capable colleague: the situation, where to start, what has to work in the end, and in which format if a test needs one. Do not name the cause, a command that solves it or a value to set, and do not mention tests. No headings like "Acceptance criteria" are needed in a short message.
