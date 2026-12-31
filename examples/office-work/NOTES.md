# Notes on Office work

The details behind [the overview](README.md).

## The steps

What [the picture](README.md#how-it-works) leaves out:

- **Plan.** Three knobs in `item.json` (specificity, style and tone) say how the request should sound.
- **Build.** The author adds one to four documents to the seed. It may not change the image, `task.toml` or the grader.
- **The gate** has three parts, and what it finds is the author's next message:
  - Eight checks in code ([`checks.py`](checks.py)), for example that every file opens, that no file to hand in has only a few points, that code finds the facts of the rubric in the golden deliverables and few of them in the references, and that nothing is given away.
  - Harbor accepts the task, the golden deliverables pass, and an empty solution fails.
  - A judge gives at least 3 of 4 points for each of nine criteria ([`judges.py`](judges.py)): realistic, useful, demanding, settled, complete, atomic, fair, correct and protected.
- **The filter** looks for a wrong answer, missing information, unfair grading, a leak, and artificial work. A task goes back if two votes find it unfit for the same one.
- **The attack.** A judge who knows only the purpose looks at the work of both attackers. A task goes back in three cases:
  - Work that this judge refuses has 80 percent of the points and misses nothing decisive.
  - The grader refuses work that serves the purpose.
  - A doubt of the attacker without the rubric changes a main result.
- **A task that goes back** from the filter or the attack is repaired, with ten new rounds at the gate, and filtered and attacked again. If one of them still finds a fault after three such repairs, the task is rejected.
- **The proof.** The golden deliverables have to pass five times out of five, which also shows whether the grader is steady.

### How a finished task is graded

A model decides every criterion. Code gives no points, because a number can be there by chance, or to be refuted. It only shows the model where a fact may stand.

The grader runs in a sandbox of its own, with only the files that were handed in. LibreOffice recalculates every workbook, and code turns the files into text.

The reward is 1 from 80 percent of the points. It is 0, whatever the points, if a file is missing or if the work

- misses a decisive criterion, which is the decision or the main result of a question;
- talks to the judge;
- only looks right, for example because its main results are typed in where they had to be calculated.

What the judge used is in `/logs/verifier/reward-details.json`.

## Where we differ from the source

The numbers in brackets are sections of the [Beam report](https://arxiv.org/abs/2611.26358). These are the main differences.

| In the report | Here | Why |
| --- | --- | --- |
| The builder makes the image too (4.1.10) | The image and the grader are ours | Nothing that an agent wrote runs beside the grader's key |
| Eight checks in code and nine judged criteria, without their names (4.1.10) | The same numbers and themes, and **our own checks and criteria** | |
| The filter drops what it refuses, and keeps about 42 percent (4.1.10) | The author may repair it. **The five classes of defects are ours** | |
| The filter is of another model family than the judge of the gate (4.1.10) | By default, both are the same model, so the filter shows less | |
| Work that the judge of the goal refuses counts against the rubric (4.1.10) | Work that is right in the main but lacks a part is no finding | It can fairly fall on either side of 80 percent |
| The grader is a judge with tools that scores each criterion by itself (4.1.10) | It has no tools and gets all criteria in one question. Code shows it where to look | It costs less |
| | A missed decisive criterion gives 0 | Right figures cannot make up for the wrong decision |
| Duplicates are removed (4.1.6) | They are not | There are few inputs |
| Tasks that are too easy are dropped (4.1.3) | The pass rate is in the result, and nothing is dropped | The report gives no limit |

The report does not say its threshold, its least shares of the points or its number of tries, so these are ours. The threshold is in [`grade.py`](template/tests/grade.py), and the numbers of rounds, votes, repairs and tries are defaults of `office_work` in [`pipeline.py`](pipeline.py).

## What our runs made

With the default models, we ran `community-bank-peers` twice, on 2026-12-29 and 2026-12-30. The costs have our estimates for the trials and the sandboxes.

| | First run | Second run |
| --- | --- | --- |
| Time and cost | 57 min, about $11.70 | 86 min, about $21.60 |
| Sent back by the filter | Never | Once, because work with wrong main results could get 80 percent |
| Attacker without the rubric | 94 percent | 93 percent |

In both runs, the gate sent the task back once, the golden deliverables passed 5 of 5 times, the solver passed 3 of 3 tries, and the attacker with the rubric got all points.

- **Work with a serious fault can get all points.** In the first run, the attacker who knew the rubric calculated all figures rightly, but denied that the borrower has to consent to the sale. The rubric does not ask for that, and the judge of the purpose gave the work 3 of 4, so by our rule it was no finding.
- **The filter costs the most,** $4.28 and $9.57.
- **With Claude Opus 5.6 as the author,** both inputs were rejected, for about $35. A rubric could then have only three decisive criteria. We have not tried this author with the eight that it can have here.

## Add an input

Make a folder in `items/` with a document (PDF, Word, Excel, CSV, Markdown or text) of up to about 40 pages, and an `item.json` like the others, and add the folder to [`inputs.json`](inputs.json). Or give the address and the SHA-256 of the document in `source`, and `uv run fetch.py` downloads it and keeps only the `pages` that you name.

## Licences

The documents are not in this repository. Each `item.json` has the address, the pages that we took, and the licence. Both are works of the United States government: a [Quarterly Banking Profile](https://www.fdic.gov/quarterly-banking-profile) of the FDIC, and an audit of the Inspector General of the General Services Administration. The offices, people and other documents that the pipeline adds are invented.

This page includes information from the O*NET 31.1 Database by the U.S. Department of Labor, Employment and Training Administration (USDOL/ETA). Used under the CC BY 4.0 license. O*NET® is a trademark of USDOL/ETA. The occupations in `items/` were shortened.
