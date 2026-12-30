# Notes on Terminal tasks

For a reader who wants more than [the overview](README.md): each step, a comparison with the sources, the results of our runs, and where the threads come from.

## The steps

1. **Select.** Two threads are in [`items/`](items). We picked them by reading, from those that pass [a few rules](#where-the-threads-come-from).
2. **Annotate.** A judge [labels the thread](prompts/annotate.md). Code goes on only with one that is scriptable, compatible with a terminal, verifiable, about Linux, possible in a container, and moderately hard itself: one has to find a cause. The question and its best answer are kept.
3. **Rewrite.** The author turns them into [a specification](prompts/rewrite.md), with one part for the solver and one for the builder. The cause gets another shape, and one or two more faults join it. The judge puts it into one of four tiers for each of testability, completeness and clarity. Only the top two go on. From here on, what the judge finds goes to the author's next step, also when the task passes.
4. **Build.** The author [makes the environment, the tests and a solution](prompts/build.md). Harbor runs the tests with that solution and with an empty one, and the judge reads the task. What they find goes back to the author, for up to five attempts.
5. **Evolve.** The author writes [two more variants of the instruction](prompts/evolve.md), each with fewer hints, and changes the tests until one suite is fair to all three and still strict.
6. **Calibrate.** A solver tries each variant four times. If a try failed, [an investigator](prompts/failures.md) reads what happened. A variant whose wording is at fault is dropped. A fault in the tests or the machine is in all variants, so the thread is rejected. Of the variants that are left, the one that is solved least often becomes the task, and of equals the one with fewer hints.
7. **Harden.** If every fair variant was solved every time, the author reads the tries and [makes the specification harder](prompts/harden.md), and it is graded and built again. If that task is always solved too, the thread is rejected.

## What comes from the source, and what is ours

| Step in the source | What we do | Why it differs |
| --- | --- | --- |
| MiniMax, "Seed Dataset Selection": take all of Stack Overflow, and drop posts without an accepted answer, with a low score, too long, or without a terminal tag | The same, with all of Server Fault: [`threads.py`](threads.py) | It is smaller, and about running servers. The report has no numbers, so the limits are ours. Of the 2,981 threads that are left, we tried four, and two are here |
| Annotate with seven attributes and keep what meets the strict criteria | The same without "problem quality", which no criterion uses. Code decides from the labels | "Linux/Docker-relevant" also means here: no init system, second machine or account |
| Drop noise, and select one good answer | The judge picks one of at most three answers | |
| "Query Synthesis": rewrite with environment, tools, formats and success criteria, and keep the top two of four tiers | The same, in the format of SETA's `draft_spec.md`. As in SETA, the author also gives the cause another shape and adds faults | The answer is public. The report does not say how the three qualities make one tier, so the lowest counts |
| Stage 1: an agent makes a Dockerfile and tests, and repairs them until the tests pass or a limit is reached | The same, with a limit of 5 | The limit is ours |
| SETA's guide for building: 5 to 10 tests that use the system, the solution gets the full reward, an empty one does not | The same, except that a test may pass before anything is repaired, if the whole suite fails. A skipped test counts as a failure | A test that guards what works already is useful |
| SETA's judge: six criteria, pass or fail | Code decides on complete files and a valid solution. A judge gives the other four 0 to 4 points, and each needs 3 | A detail should not hold up a task |
| Stage 2: variants with fewer hints, and unified tests for all | Three variants. A judge compares them, and looks whether the tests are still strict | The number and the judge are ours. The report only says "ensuring semantic consistency" |
| Stage 3: filter out simple tasks, and prefer few hints and a low pass rate | Four tries for each variant. The least solved one stays, and hints only break a tie. A task that is always solved is out | The number is ours. The report also counts the repairs, but that compares tasks and not variants of one |
| SETA: a judge reads why nobody solved a task. "Too hard" stays, and "design flaw" goes | The same for each variant where a try failed, also if others passed. The judge also says where the flaw is | An unclear sentence can make a variant look hard, but the other variants may be fine |
| SETA: an agent makes a harder version of a task that is solved too often | One such round, and only at a pass rate of 1. SETA does it above 0.5. The author also sees how the solver did it | MiniMax drops simple tasks from a large corpus. With a handful of threads that leaves nothing. For the filter alone, add `--set pipeline.rounds=1` |

SETA's prompts are under the Apache License 2.0. `rewrite.md`, `build.md`, `failures.md` and `harden.md` in `prompts/` and [`template/tests/test.sh`](template/tests/test.sh) are adapted from them, and say so at the top.

## What our runs made

On 2026-12-29 and 2026-12-30 we ran the pipeline with two sets of models. The solver was DeepSeek V4.1 Flash in both. The inputs `stale-mirror` (a copy that keeps deleted files) and `unwritable-database` are no longer here.

| Thread | Author and judge | How far it got | Time | Models and trials |
| --- | --- | --- | --- | --- |
| `month-old-mail` | GPT-6.2 Sol, Gemini 4 Neon | Through all stages up to the tries. The solver failed at the first variant in four of four tries, each time at the same one of seven tests. The investigator found that this test refuses a fair repair, so the thread was rejected | 38 min | $3.80 |
| `month-old-mail`, again | GPT-6.2 Sol, Gemini 4 Neon | **It became a task,** about the mail of a tool library. The investigator threw out the first and the third variant, because their wording was at fault, and the second was solved in 4 of 4 tries. So the author made the task harder. Of the new variants, only the second was not always solved, in 3 of 4 tries, and it is the request | 1 h 39 min | $10.00 |
| `stale-mirror` | GPT-6.2 Sol, Gemini 4 Neon | The judge labelled it as trivial | 9 s | $0.02 |
| `month-old-mail` | Claude Opus 5.6, GPT-6.2 Sol | **It became a task,** the one with the dairy. The build took three attempts. The solver passed the first variant in 4 of 4 tries, the second in 3 and the third in 1, so the third is the request. The investigator read the four failures and found the task fair | 2 h 28 min | $11.70 |
| `old-release` | Claude Opus 5.6, GPT-6.2 Sol | The specification was not complete: its generator for test data could not pass the checks that it asked for itself | 21 min | $1.65 |
| `unwritable-database` | Claude Opus 5.6, GPT-6.2 Sol | The specification was not complete: the order of the tests stopped a service that the next test needs | 12 min | $1.35 |
| `stale-mirror` | Claude Opus 5.6, GPT-6.2 Sol | The judge labelled it as trivial. Asked another time, the same judge had said moderate | 3 s | under $0.01 |

The costs of the three rows with `month-old-mail` have our estimates for the trials and the sandboxes in them.

In the task with the dairy, the wrong figures come from a rule that nobody wrote down: what the office enters stands, also when a driver's mail comes later. One can see it from what was paid in the months before. Two of the four tries that failed missed that. A third saw the rule, but not the mails in which the office gives the figures. The fourth is a mishap: a command that stops the mail system never returned, and the 30 minutes ran out. So the third variant was really solved in one of three tries.

Before that, four threads from Stack Overflow went through earlier versions. Two got through all stages, and their tasks were too easy or had an unclear sentence that failed the solver. That is why the author now puts rules into records and damage into data that no rewrite repairs, why there is a second, harder round, why the author gets all remarks of the judge, and why an investigator reads the failures.

## Where the threads come from

Stack Exchange has put [a dump of its sites](https://archive.org/details/stackexchange) on the Internet Archive, for everyone to share and change under CC BY-SA 4.0 if the authors are named. We use its state of 2 April 2024. Of the threads on Server Fault, 2,981 pass these rules:

- an accepted answer, and a score of at least 10 for the question;
- at most 6,000 characters in the question and the accepted answer together, as HTML;
- one of the tags `awk`, `bash`, `cron`, `linux`, `logrotate`, `nginx`, `openssl`, `rsync`, `shell`, `sqlite`, `systemd` and `ubuntu`.

We chose ours by reading. A good thread is about something that breaks on a real machine and shows in one container. Its cause has to be found there, and it has left something behind that has to be put right.

To look at the others, download `serverfault.com.7z` (860 MB) from that page into this folder:

```sh
uvx --python 3.13 py7zr x serverfault.com.7z serverfault/   # or any other program for 7z; needs 4.3 GB
python threads.py serverfault/ threads/                     # one minute; writes threads/<ID>/thread.json
```

Then copy the folders you like to `items/`. The pipeline reads the title, the tags and of each post `link`, `author`, `licence` and `text`, and `author_link` if there is one, so you can also write a `thread.json` by hand.

Do not take threads from the sites or their API: their [Acceptable Use Policy](https://policies.stackoverflow.co/stack-overflow/acceptable-use-policy/) forbids collecting posts by program to build or test generative AI without written consent. Dumps from July 2024 on are [given only to those](https://www.devclass.com/development/2024/07/30/stack-exchange-restricts-access-to-dump-of-user-contributed-data-critics-complain-this-contradicts-license/1625192) who agree not to train a language model with them.

The posts are under [CC BY-SA](items/LICENSE.md), and a task made from them has to be passed on under it too, together with its `SOURCE.md`.
