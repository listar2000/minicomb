Several developers each tried the same development task on their own, and hidden tests judged them. Each try is a trial. Find out whether the tests are right, and whether they judged each trial rightly.

`task/instruction.md` is the statement, and all that they were told. `original/` has the reference implementation, `task/tests/` the hidden tests. `/reading/trials` holds the trials: `summary.md` says which passed, and each `trial-<n>/` has the submitted code as `verifier/submission.patch`, what the tests printed as `verifier/test-stdout.txt`, and what the developer did in `agent/`.

**First the tests.** Write down for yourself what a right solution needs, from the statement alone. Then read every assertion and look for two kinds of fault:

- `asks for too much`: an assertion that a solution can fail although it does what the statement says, or what one fair reading of it says. Look closely at the tests that failed in a trial.
- `lets a fault pass`: a solution that breaks something that the statement clearly asks for passes all tests, or fails only for another reason.

**Then the trials.** Read the code of each and decide whether it satisfies the statement, before you look at what the tests said. Run it if that helps: `rm -rf /app && cp -r start /app && cd /app && bash /workspace/setup.sh`, then apply the patch. In the same way you can set up `original/`. Compare it with the statement, not with the reference: a different design is right if it does what the statement says. If you find a fault that no test noticed, it is also a fault of the tests. That holds as well if the trial failed for another reason.

These rules hold for both parts:

- Something is a fault only if a sentence of the statement, read on its own, rules it out. Where the statement says nothing, every behaviour is right, also one that the original does not have. So is every behaviour in the cases that `left_open` in `feature.json` lists.
- The input has to be ordinary use of the feature, made only of what the statement talks about. An extension, a setting, a type of data or an odd value that it does not name does not count, and neither does a case that you built to break this code. Run the input on the original too: where the original does the same, it does not count.
- Style, speed and missing documentation do not count.

Any fault of the tests throws the task away. So name each one that these rules let stand, and no other.

Write `audit.json` with exactly these keys:

- `test_faults`: a list that is empty if the tests are right. Each entry has `kind` (one of the two above), `test` (the name of the test, or of the one that should have noticed the fault) and `why`: the sentence of the statement, the input, and the result that is wrongly refused or accepted.
- `trials`: a list with exactly one entry for each trial that got a reward, with `trial` (such as `trial-1`), `right` (true or false: whether the submitted code satisfies the statement) and `why`, with the evidence in one to four sentences.
