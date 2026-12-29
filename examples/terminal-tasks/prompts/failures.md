<!-- Adapted from the trajectory judge of SETA (github.com/camel-ai/seta, datasynth/evol_pipeline/agents/traj_judge_prompt.md), Apache License 2.0. Shortened and changed. -->

A solver tried the terminal task in `task/` several times, and failed at least once. Find out why. The solver saw only `task/instruction.md` and the container that `task/environment/` describes. `/reading/trials/summary.md` says how each trial ended, and the folder of a trial has what the solver did and what the tests printed.

For each test that failed, compare three things: what the test demands, what the instruction and the machine say about it, and what the solver did.

The verdict is the first of these that is true of any failed test:

1. **`flaw_in_task`**: the fault is in the tests or the environment, which all variants of the instruction share. The test refuses a solution that is right, whatever the instruction says, or the environment does not work as the instruction says. The thread is given up then.
2. **`flaw_in_wording`**: another sentence in this instruction would settle it. The test demands a format, name, value or way of working that neither the instruction nor the machine tells, or the instruction puts it differently, or in a sentence with two readings. Only this variant is dropped then. The others are in `variants/`.
3. **`hard`**: the instruction is clear and the test is right, but the solver missed something, broke something, stopped early or ran out of time.

Different failures in different trials point to `hard`, and the same assertion in several trials is a reason to look closely at the test. That some trials passed does not make a test right. In `why`, name the tests and quote what decides.
