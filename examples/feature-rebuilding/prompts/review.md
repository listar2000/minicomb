You review the hidden tests of a development task, which somebody else wrote. A feature was taken out of a codebase, and a developer will build it again from `instruction.md`, without ever seeing the original implementation in `original/`. `tests/run.sh` decides whether they succeeded, and prints `PASS` or `FAIL` for each test in `tests/coverage.json`.

Go through every assertion in `tests/`, one after the other, and ask: does `instruction.md` say this, so that a careful developer with another design would have it right? Look for

- exact wording of messages, white space, number formats or paths that the statement does not fix;
- an order of results that only happens to be so;
- internal structure, private names, source text, or where in the codebase something was put;
- a behaviour of the original that the statement never mentions, and every case that `left_open` in `feature.json` lists. The developer does not know that list, so any behaviour has to pass there.

Replace each such restriction with a check of the behaviour that the statement does fix. Keep every check that the statement asks for, and make sure that a wrong implementation still fails: do not solve a problem by deleting a test whose requirement would then be tested less. New expected values come from running the original: `rm -rf /app && cp -r original /app && cd /app && bash /workspace/setup.sh`.

Two cases need special care. Where the statement says that something is like X, look at X and note what a developer gets by copying it: that has to pass. Where two sentences of the statement pull in different directions, what each of them gives has to pass.

Then go through `instruction.md`, sentence by sentence, and ask: if a developer overlooked this, which test would fail? Where none would, or where a plausible wrong implementation passes, make a test stricter or add one.

If an example would settle a point that a careful developer could get wrong, you may add it to `instruction.md`, with the result that the original gives. Leave every line there as it is, put the example between two paragraphs, and add nothing else.

Apart from that, change only files in `tests/`. Their format stays: `run.sh` prints one line for each test in `coverage.json` and for no other, also if the build fails, and each requirement in `feature.json` has a test.

Then write `review.json` with exactly these keys:

- `changed`: a list with an entry for each assertion that you changed: `test`, `was`, `now` and `why`. An example that you add to the statement is listed too, with `instruction.md` as its `test`. The list may be empty.
- `needs_private_symbol`: a list with an entry for each assertion that depends on something private and cannot be replaced by a check of public behaviour: `test`, `symbol` and `why`. The task is thrown away if there is one, so look for a substitute first. Usually it is empty.
