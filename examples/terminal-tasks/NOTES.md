# Notes on Terminal tasks

For a reader who wants more than [the overview](README.md): each step, where we differ from the sources, the results of our runs, and where the threads come from.

## The steps

1. **Select.** Two threads are in [`items/`](items). We picked them by reading, from those that pass [a few rules](#where-the-threads-come-from).
2. **Annotate.** A judge [labels the thread](prompts/annotate.md). Code goes on only with one that is scriptable, compatible with a terminal, verifiable, about Linux, possible in a container, and moderately hard itself: one has to find a cause. The question and its best answer are kept.
3. **Rewrite.** The author turns them into [a specification](prompts/rewrite.md), with one part for the solver and one for the builder. The cause gets another shape, and one or two more faults join it. The judge puts it into one of four tiers for each of testability, completeness and clarity. Only the top two go on. From here on, what the judge finds goes to the author's next step, also when the task passes.
4. **Build.** The author [makes the environment, the tests and a solution](prompts/build.md). Harbor runs the tests with that solution and with an empty one, and the judge reads the task. What they find goes back to the author, for up to five attempts.
5. **Evolve.** The author writes [two more variants of the instruction](prompts/evolve.md), each with fewer hints, and changes the tests until one suite is fair to all three and still strict.
6. **Calibrate.** A solver tries each variant four times. If any trial fails, the investigator [explains why](prompts/why_it_failed.md). A variant whose wording is at fault is dropped. A fault in the tests or the machine is in all variants, so the thread is rejected. Of the variants that are left, the one that is solved least often becomes the task, and of equals the one with fewer hints.
7. **Make harder.** If every fair variant was solved every time, the author reads the tries and [makes the specification harder](prompts/make_harder.md), and it is graded and built again. If that task is always solved too, the thread is rejected.

Two [shared functions](../../docs/api/components.md) would lose information here. `explain_failures` judges each failed trial on its own. Our investigator compares all trials of a variant to tell a hard task from a flaw in its wording, tests or environment. All rounds of `harden` share one fork. When `harden` returns, it copies only the task folder back to the workspace, leaving the harder `spec.md` on the fork.

## Where we differ from the sources

The steps are those of MiniMax. Where its report has no detail, we follow [SETA](https://github.com/camel-ai/seta). These are the main differences.

| In the source | Here | Why |
| --- | --- | --- |
| MiniMax takes all of Stack Overflow | Server Fault, of which we tried four threads | It is smaller, and about running servers |
| MiniMax labels seven attributes | Six, without "problem quality" | No criterion uses it |
| SETA: each test fails before the repair | A test may pass before it, if the whole suite fails | A test that guards what works already is useful |
| SETA's judge says pass or fail for six criteria | Code decides two of them. For the others, a judge gives 0 to 4 points, and each needs 3 | A detail should not hold up a task |
| MiniMax writes variants with fewer hints | Three variants, and a judge who compares them | The report does not say how many, or who looks at them |
| SETA throws out a flawed task that nobody solved | An investigator looks at each variant where a try failed | An unclear sentence can make one variant look hard |
| SETA makes a task harder above a pass rate of 0.5, and MiniMax drops simple ones | One harder round, and only at a pass rate of 1 | With a handful of threads, dropping leaves nothing |

The limits, such as five attempts for a build and four tries for each variant, are ours too.

SETA's prompts are under the Apache License 2.0. `rewrite.md`, `build.md`, `why_it_failed.md` and `make_harder.md` in `prompts/` and [`template/tests/test.sh`](template/tests/test.sh) are adapted from them, and say so at the top.

## What our runs made

On 2026-12-29 and 2026-12-30, with DeepSeek V4.1 Flash as the solver. The costs of `month-old-mail` have our estimates for the trials and the sandboxes.

| Thread | Author and judge | How far it got | Time | Cost |
| --- | --- | --- | --- | --- |
| `month-old-mail` | GPT-6.2 Sol, Gemini 4 Neon | Rejected at the tries, because one test refuses a fair repair | 38 min | $3.80 |
| `month-old-mail`, again | GPT-6.2 Sol, Gemini 4 Neon | **A task,** after a harder round. The solver passed 3 of 4 tries | 1 h 39 min | $10.00 |
| `month-old-mail` | Claude Opus 5.6, GPT-6.2 Sol | **A task.** The solver passed 1 of 4 tries | 2 h 28 min | $11.70 |
| `old-release` | Claude Opus 5.6, GPT-6.2 Sol | The specification was not complete | 21 min | $1.65 |

Two more threads, which are no longer here, were rejected early: one as trivial, and one for its specification.

Read the failures before you call a task hard. In the third row, four tries failed over two variants. Two missed a rule that has to be found on the machine, as intended. One saw the rule, but not all the mails that it needed. The last ran out of time, because a command that stops the mail system never returned.

## Where the threads come from

Stack Exchange has put [a dump of its sites](https://archive.org/details/stackexchange) on the Internet Archive, for everyone to share and change under CC BY-SA 4.0 if the authors are named. We use its state of 2 April 2024. Of the threads on Server Fault, 2,981 pass these rules:

- an accepted answer, and a score of at least 10 for the question;
- at most 6,000 characters in the question and the accepted answer together, as HTML;
- one of the tags `awk`, `bash`, `cron`, `linux`, `logrotate`, `nginx`, `openssl`, `rsync`, `shell`, `sqlite`, `systemd` and `ubuntu`.

We chose ours by reading. A good thread is about something that breaks on a real machine and shows in one container. Its cause has to be found there, and it has left something behind that has to be put right.

To look at the others, download `serverfault.com.7z` (860 MB) from that page into this folder:

```sh
uvx --python 3.13 py7zr x serverfault.com.7z serverfault/   # or any other program for 7z; needs 4.3 GB
python threads.py serverfault/ threads/                     # one minute; writes threads/<ID>.json
```

Then copy the files you like to `items/`, and add them to [`inputs.json`](inputs.json). The pipeline reads the title, the tags and of each post `link`, `author`, `licence` and `text`, and `author_link` if there is one, so you can also write such a file by hand.

Do not take threads from the sites or their API: their [Acceptable Use Policy](https://policies.stackoverflow.co/stack-overflow/acceptable-use-policy/) forbids collecting posts by program to build or test generative AI without written consent. Dumps from July 2024 on are [given only to those](https://www.devclass.com/development/2024/07/30/stack-exchange-restricts-access-to-dump-of-user-contributed-data-critics-complain-this-contradicts-license/1625192) who agree not to train a language model with them.

The posts are under [CC BY-SA](items/LICENSE.md), and a task made from them has to be passed on under it too, together with its `SOURCE.md`.
