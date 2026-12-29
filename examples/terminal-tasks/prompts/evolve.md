The task in `task/` works. Its instruction says more than a real request would. Write variants of the instruction that give fewer hints, and make one test suite that is fair to all of them.

`variants/1.md` is the instruction as it is. Write:

- **`variants/2.md`**: the same request without the hints. Take out paths, names of files and services, and expected output that a capable person finds by looking around on the machine.
- **`variants/3.md`**: what somebody who only sees the symptom would write, in a few sentences. What is wrong from where they stand, and what they need in the end. Nothing about where to look.

All variants ask for the same end result, so one solution is right for all. Take out how and where, never what: a name, a format or a limit that a test needs and that nobody could find on the machine or would do by default has to stay in every variant. Say it as what somebody needs, not as a list of traps, because a requirement that points at a hidden fault is a hint too.

Then read `task/tests/test_outputs.py` again, once for each variant, as someone who has read only that variant. Where a test leans on the wording of `variants/1.md`, or on how `task/solution/solve.sh` does it, change the test so that it checks the logic of the task. Keep 5 to 10 tests, and do not make them weaker against careless work.

Each variant, with what the machine shows, has to settle each thing that a test looks at. Search for sentences with two readings. "One row per station" is one: does a station without readings get a row? Either the request says it, or the tests take both. You may repair such a sentence in `variants/1.md` too, and leave the rest of it as it is. This message may end with what a judge found in the task. Settle each point in the same way.

You may change only the files in `variants/` and `task/tests/test_outputs.py`. Afterwards the tests run again with the task's own solution and with one that does nothing.
