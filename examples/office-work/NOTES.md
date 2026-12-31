# Notes on Office work

For a reader who wants more than [the overview](README.md): each step, where we differ from the source, the results of our runs, how to add an input, and licences.

## The steps

1. **Read the seed.** A model rejects a document that cannot carry a piece of work for this occupation.
2. **Describe.** A model plans the situation, the request, the other documents and the mistakes that a careless person would make. Three knobs in `item.json` (specificity, style and tone) say how the request should sound.
3. **Build.** One agent writes the request, one to four documents that go with the seed, the golden deliverables and the rubric. The Dockerfiles, `task.toml` and the grader are ours, from [`template/`](template) and [`image/`](image), and it may not change them.
4. **The gate** follows each attempt, and what it finds is the agent's next message, for up to ten rounds:
   - Eight checks in code ([`checks.py`](checks.py)), for example that every file opens, that no file to hand in has only a few points, that code finds the facts of the rubric in the golden deliverables and few of them in the references, and that nothing is given away.
   - Harbor accepts the task, the golden deliverables pass, and an empty solution fails.
   - A judge gives 0 to 4 points for nine criteria ([`judges.py`](judges.py)): realistic, useful, demanding, settled, complete, atomic, fair, correct and protected. Each needs 3.
5. **An independent filter.** Three judges of another model family look for five classes of defects: a wrong answer, missing information, unfair grading, a leak, and artificial work. The task passes unless two of them find it unfit for the same class.
6. **Attack.** One agent knows the rubric and tries to get the points without doing the work. Another knows only the request, does the work, and lists its doubts. A judge who knows only the purpose looks at both. It is a finding if work that this judge refuses has 80 percent of the points and misses nothing decisive, if the grader refuses work that serves the purpose, or if a doubt changes a main result.

   What steps 5 and 6 find goes back to the author, and the repaired task goes through steps 4 to 6 again, with ten new rounds. If it still has such a fault after three repairs, it is rejected.
7. **Try it out.** The golden deliverables have to pass five times out of five, which also shows whether the judge is steady, and a strong model at least once in three tries.

The grader runs in a sandbox of its own that gets only the files that were handed in. LibreOffice recalculates every workbook, whatever results it brings along, and code turns the files into text. **A model decides every criterion.** Code gives no points, because a number can be there by chance, or to be refuted. It only shows the model where a fact may stand. So **the finished task needs a key for a model to be graded**. The reward is 1 from 80 percent of the points. It is 0 if a file is missing, if the work misses a decisive criterion, which is the decision or the main result of a question, and if it talks to the judge or only looks right, for example because its main results are typed in where they had to be calculated. What the judge used is in `/logs/verifier/reward-details.json`.

## Where we differ from the source

The numbers in brackets are sections of the [Beam report](https://arxiv.org/abs/2611.26358). These are the main differences.

| In the report | Here | Why |
| --- | --- | --- |
| The builder makes the image too (4.1.10) | The image and the grader are ours | Nothing that an agent wrote runs beside the grader's key |
| Eight checks in code and nine judged criteria, without their names (4.1.10) | The same numbers and themes, and **our own checks and criteria** | |
| The filter drops what it refuses, and keeps about 42 percent (4.1.10) | The author may repair it, up to three times. **The five classes of defects are ours** | |
| The filter is of another model family than the judge of the gate (4.1.10) | By default, both are the same model, so the filter shows less | |
| Work that the judge of the goal refuses counts against the rubric (4.1.10) | Work that is right in the main but lacks a part is no finding | It can fairly fall on either side of 80 percent |
| The grader is a judge with tools that scores each criterion by itself (4.1.10) | It has no tools and gets all criteria in one question. Code shows it where to look | It costs less |
| Nothing about criteria that decide alone | A missed decisive criterion gives 0 | Right figures cannot make up for the wrong decision |
| Duplicates are removed (4.1.6) | They are not | There are few inputs |
| Tasks that are too easy are dropped (4.1.3) | The pass rate is in the result, and nothing is dropped | The report gives no limit |

The threshold of 80 percent, the least shares of the points and the three tries of the solver are ours too, because the report does not say its own. The numbers are the defaults of `office_work` in [`pipeline.py`](pipeline.py).

## What our runs made

With the default models, we ran `community-bank-peers` twice, on 2026-12-29 and 2026-12-30. The costs have our estimates for the trials and the sandboxes.

| | First run | Second run |
| --- | --- | --- |
| Time and cost | 57 min, about $11.70 | 86 min, about $21.60 |
| Sent back by the gate | Once | Once |
| Sent back by the filter | Never | Once, because work with wrong main results could get 80 percent |
| Golden deliverables | Passed 5 of 5 times | Passed 5 of 5 times |
| Solver | Passed 3 of 3 tries | Passed 3 of 3 tries |
| Attacker without the rubric | 94 percent | 93 percent |
| Attacker with the rubric | All points | All points |

- **Work with a serious fault can get all points.** In the first run, the attacker who knew the rubric calculated all figures rightly, and then denied in the memo that the borrower has to consent to the sale. The rubric does not ask for that, and the judge of the purpose gave the work 3 of 4, so by our rule it was no finding.
- **The filter costs the most,** $4.28 and $9.57 in these runs.
- **With Claude Opus 5.6 as the author,** both inputs were rejected, for about $35. That was before a rubric could have more than three decisive criteria. We have not tried that author again.

## Add an input

Make a folder in `items/` with a document (PDF, Word, Excel, CSV, Markdown or text) of up to about 40 pages, and an `item.json` like the others, and add the folder to [`inputs.json`](inputs.json). Or give the address and the SHA-256 of the document in `source`, and `uv run fetch.py` downloads it and keeps only the `pages` that you name. The document becomes part of the task, so its licence has to let you share it.

## Licences

The documents are not in this repository. Each `item.json` says where its document comes from, which pages we took, and its licence. Both are works of the United States government: a [Quarterly Banking Profile](https://www.fdic.gov/quarterly-banking-profile) of the FDIC, and an audit of the Inspector General of the General Services Administration. The offices, people and other documents that the pipeline adds are invented.

This page includes information from the O*NET 31.1 Database by the U.S. Department of Labor, Employment and Training Administration (USDOL/ETA). Used under the CC BY 4.0 license. O*NET® is a trademark of USDOL/ETA. The occupations in `items/` were shortened.
