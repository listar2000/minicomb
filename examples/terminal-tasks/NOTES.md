# Notes on Terminal tasks

The details behind [the overview](README.md).

## The steps

What [the picture](README.md#how-it-works) leaves out:

- **Labels.** A question [has to be](prompts/annotate.md) scriptable, compatible with a terminal, verifiable, about Linux, possible in a container, and moderately hard itself: one has to find a cause.
- **The specification** has [one part for the solver and one for the builder](prompts/rewrite.md). The cause gets another shape, and one or two more faults join it. The judge gives it a tier for each of testability, completeness and clarity, and each has to be one of the top two.
- **The proof.** Harbor runs the tests with the solution and with an empty one.
- **Three requests.** The author [changes the tests](prompts/evolve.md) until one suite is fair to all three and still strict.
- **Remarks.** What the judge finds wanting in work that passes is told to the author in the next step.
- **Failures.** If any of the four tries of a request fails, the investigator [compares them all](prompts/why_it_failed.md) to tell a hard task from a flaw. Of requests that are solved equally often, the one with fewer hints becomes the task.
- **Harder.** The author reads the tries and [makes the specification harder](prompts/make_harder.md), and it is graded and built again. If that task is always solved too, the thread is rejected.

Two [shared functions](../../docs/api/components.md) do not fit here: `explain_failures` judges each failed trial on its own, and `harden` copies only the task folder back to the workspace, not the harder `spec.md`.

## Where we differ from the sources

The steps are those of MiniMax. Where its report has no detail, we follow [SETA](https://github.com/camel-ai/seta). Limits such as five attempts and four tries are ours. These are the main differences.

| In the source | Here | Why |
| --- | --- | --- |
| MiniMax takes all of Stack Overflow | Server Fault, of which we tried four threads | It is smaller, and about running servers |
| MiniMax labels seven attributes | Six, without "problem quality" | No criterion uses it |
| SETA: each test fails before the repair | A test may pass before it, if the whole suite fails | A test that guards what works already is useful |
| SETA's judge says pass or fail for six criteria | Code decides two of them. For the others, a judge gives 0 to 4 points, and each needs 3 | A detail should not hold up a task |
| MiniMax writes variants with fewer hints | Three variants | The report does not say how many |
| SETA throws out a flawed task that nobody solved | An investigator looks at each variant where a try failed | An unclear sentence can make one variant look hard |
| SETA makes a task harder above a pass rate of 0.5, and MiniMax drops simple ones | One harder round, and only at a pass rate of 1 | With a handful of threads, dropping leaves nothing |

SETA's prompts are under the Apache License 2.0. `rewrite.md`, `build.md`, `why_it_failed.md` and `make_harder.md` in `prompts/` and [`template/tests/test.sh`](template/tests/test.sh) are adapted from them, and say so at the top.

## What our runs made

On 2026-12-29 and 2026-12-30, with DeepSeek V4.1 Flash as the solver. The costs of `month-old-mail` have our estimates for the trials and the sandboxes.

| Thread | Author and judge | How far it got | Time | Cost |
| --- | --- | --- | --- | --- |
| `month-old-mail` | GPT-6.2 Sol, Gemini 4 Neon | Rejected at the tries, because one test refuses a fair repair | 38 min | $3.80 |
| `month-old-mail`, again | GPT-6.2 Sol, Gemini 4 Neon | **A task,** after a harder round. The solver passed 3 of 4 tries | 1 h 39 min | $10.00 |
| `month-old-mail` | Claude Opus 5.6, GPT-6.2 Sol | **A task.** The solver passed 1 of 4 tries | 2 h 28 min | $11.70 |
| `old-release` | Claude Opus 5.6, GPT-6.2 Sol | The specification was not complete | 21 min | $1.65 |

Two other threads, which are not in `items/`, were rejected early: one as trivial, and one for its specification.

Read the failures before you call a task hard. In the third row, four tries failed over two variants. Two missed a rule that has to be found on the machine, as intended. One saw the rule, but not all the mails that it needed. The last ran out of time, because a command that stops the mail system never returned.

## Where the threads come from

Stack Exchange has put [a dump of its sites](https://archive.org/details/stackexchange) on the Internet Archive, under CC BY-SA 4.0. We use its state of 2 April 2024. Of the threads on Server Fault, 2,981 pass these rules:

- an accepted answer, and a score of at least 10 for the question;
- at most 6,000 characters in the question and the accepted answer together, as HTML;
- one of the tags `awk`, `bash`, `cron`, `linux`, `logrotate`, `nginx`, `openssl`, `rsync`, `shell`, `sqlite`, `systemd` and `ubuntu`.

We chose the two in [`items/`](items) by reading. A good thread is about something that breaks on a real machine and shows in one container. Its cause has to be found there, and it has left something behind that has to be put right.

To look at the others, download `serverfault.com.7z` (860 MB) from that page into this folder:

```sh
uvx --python 3.13 py7zr x serverfault.com.7z serverfault/   # or any other program for 7z; needs 4.3 GB
python threads.py serverfault/ threads/                     # one minute; writes threads/<ID>.json
```

Then copy the files you like to `items/`, and add them to [`inputs.json`](inputs.json). You can also write such a file by hand, like [this one](items/month-old-mail.json). Each post needs its `text`, `link`, `author` and `licence`.

Do not take threads from the sites or their API: their [Acceptable Use Policy](https://policies.stackoverflow.co/stack-overflow/acceptable-use-policy/) forbids collecting posts by program to build or test generative AI without written consent. Dumps from July 2024 on are [given only to those](https://www.devclass.com/development/2024/07/30/stack-exchange-restricts-access-to-dump-of-user-contributed-data-critics-complain-this-contradicts-license/1625192) who agree not to train a language model with them.

Pass a finished task on only under [CC BY-SA](items/LICENSE.md), like the posts, and together with its `SOURCE.md`.
