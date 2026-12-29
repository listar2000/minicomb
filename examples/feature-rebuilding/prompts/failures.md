Several developers each tried the same development task on their own, and hidden tests judged them. Each try is a trial. The tests that are named below failed in two or more trials. Find out whether that is the fault of the developers or of the statement.

`task/instruction.md` is the statement, and all that the developers were told. `task/tests/` has the hidden tests, `original/` the reference implementation. `/reading/trials` holds the trials: each `trial-<n>/` has the submitted code as `verifier/submission.patch`, what the tests printed as `verifier/test-stdout.txt`, and what the developer did and thought in `agent/`. `measured.json` says under `failed_tests` what failed in which trial. A test that printed no result has failed too.

For each test below, answer one question: **is there a fair reading of the statement by which the code of one of the trials that failed this test does the right thing there?**

Find the sentences that the test rests on, and read them as a developer who knows neither the original nor the tests. Look at how the developers understood them. There is another reading if two sentences pull in different directions, if "like X" gives something else once one looks at X, if a public standard that the feature follows says something else, if a rule that nobody would expect stands there without an example, or if the test looks at a case that `left_open` in `feature.json` lists. That most developers read it the same way is a sign. That the original behaves as the test wants is none.

There is no other reading if the statement settles the point clearly, and the developers overlooked it or made a mistake.

Write `failures.json` with one key, `tests`: a list with exactly one entry for each test below, with `test` (its name), `other_reading` (true or false) and `why`: the sentence, how the developers read it and what the test wants, in one to three sentences.

The tests:

