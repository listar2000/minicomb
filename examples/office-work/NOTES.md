# Notes on Office work

For a reader who wants more than [the overview](README.md): each step, a comparison with the source, the results of our runs, how to add an input, and licences.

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

The grader runs in a sandbox of its own that gets only the files that were handed in. LibreOffice recalculates every workbook, whatever results it brings along, and code turns the files into text. **A model decides every criterion.** Code gives no points, because a number can be there by chance, or to be refuted. It only shows the model where a fact may stand. So **the finished task needs a key for a model to be graded**. The reward is 1 from 80 percent of the points. It is 0 if a file is missing, if the work misses a decisive criterion, which is the decision or the main result of a question, and if it talks to the judge or only looks right, for example because its main results are typed in where they had to be calculated. What the judge used is in `/logs/verifier/judge-usage.json`.

## What comes from the source, and what is ours

| In the report | Here | Why it differs |
| --- | --- | --- |
| Real professional documents, paired with O*NET occupations (4.1.10) | The same, with documents and occupations chosen by hand | The report's collection is not public |
| A judge drops seeds that cannot carry a task (4.1.6) | The same | It accepted all four that we tried |
| Descriptions with knobs for specificity, style and tone (4.1.6) | The same, with the knobs fixed for each input | Two runs can be compared |
| One agent builds everything in one episode: request, two to five references with the seed byte for byte, golden deliverables, weighted rubric, image (4.1.10) | The same, but the image and the grader are ours | Nothing that an agent wrote runs beside the grader's key |
| Eight deterministic validators and nine judged criteria under four themes, up to ten rounds (4.1.10) | The same numbers and themes | The report does not name them, so **the eight checks and nine criteria are ours** |
| A filter by another model family, three votes over five classes of defects (4.1.10) | The same, but the author may repair what it finds. **The five classes are ours** | The report's filter is also of another family than the judge of the gate. By default, ours is the same model as that judge, and shows less. The report's keeps about 42 percent and drops the rest. Ours sends the task back. It refused each task of our earlier versions at first sight. Of the three made with the present rules, it passed two and refused one |
| Static checks of the rubric: coverage, atomicity, observability, no duplicates, weights (4.1.10) | Part of the gate, in code where that is possible | The author can repair what they find |
| Attackers with and without the rubric, and the rubric's judge against a judge of the goal, on the same files (4.1.10) | The same, with three repairs. Work that is right in the main but lacks a part is no finding | The report gives no number of repairs, and such work can fairly fall on either side of 80 percent |
| A strong model solves it within k attempts (4.1.6) | `tries=3` | The report does not say k |
| Tasks that are too easy are dropped (4.1.3) | Not done; the pass rate is in the result | The report gives no limit |
| The golden deliverables get 1 and an empty solution 0, five times each (4.1.6) | Five times and once | Our grader gives 0 in code when a file is missing |
| A judge with tools grades in a separate sandbox, "scoring each criterion independently", and a threshold gives 0 or 1 (4.1.10) | **The judge decides every criterion here too**, but it has no tools and gets all of them in one question. Code looks up facts and shows it where to look. The threshold is 0.8 | It costs less, and the report does not give its threshold |
| Nothing about criteria that decide alone | A missed decisive criterion gives 0 | **Ours**: right figures cannot make up for the wrong decision, or for a question that was answered wrongly |
| During training, a judge of integrity gives 0 for work that only games the criteria (4.1.10) | One question of the grader | It sees the files and not how they were made |
| Duplicates are removed (4.1.6), and training runs show weak rewards (4.1.10) | Left out | There are few inputs and no training |

The numbers are the defaults of `office_work` in [`pipeline.py`](pipeline.py), and `--set pipeline.rounds=4` changes one for a run. The least shares of the points are ours: a tenth for each question, for each file half of an even share, and a third for facts that code can look up, because the gate can compare these with the golden deliverables and the references, and the judge is shown where to look.

## What our runs made

All runs but one were on 2026-12-29. The costs have our estimates for the trials, with the grader in them, and for the sandboxes.

**With the default models,** we ran `community-bank-peers` twice. The first run had the pipeline as it is here, except for three small things that we changed after it: what the judges are told of a chart, the most decisive criteria, and the check of file names. It went through all seven steps in 57 minutes, for about $11.70. The gate sent the first draft back because it had no penalty for some wrong answers. The filter had nothing against the second one. The attacker who did not know the rubric got 94 percent. The golden deliverables passed five times of five, and the solver three times of three. The filter alone cost $4.28, the judge of the gate $2.57, the judge of the purpose $1.61, and the author $0.53.

**The attacker who knew the rubric got all points with work that has three serious faults.** It calculated all figures rightly, and then did wrong what the rubric does not ask for: the memo denies that the borrower has to consent to the sale, the chart called "Headroom by option" shows the income, and both sheets are locked with a password, though the manager wants to update them. The judge of the purpose gave it 3 of 4 for the first fault, so by our rule it was no finding. The other two could not be seen in the text of the files. Since then, the judges and the grader are told which cells a chart shows and whether a sheet is locked.

**The second run,** on 2026-12-30, took 86 minutes and about $21.60. It asks how much of a pipeline of real estate loans a bank should release under its own ceiling. All three votes of the filter refused the first task, because work with wrong main results could still get 80 percent. The second one was sent back once by the gate, for a missing penalty, and then passed the filter. The filter alone cost $9.57. The golden deliverables passed five times of five, and the solver three times of three. The attacker without the rubric got 93 percent. **The one who knew the rubric got all points again,** with files that have a table with amounts under the heading of percentages, the wrong year in both titles, and a remark that contradicts the results. The judge of the purpose gave it 2 of 4, which is no finding by our rule.

**With Claude Opus 5.6 as the author,** Claude Sonnet 5.6 as the judge of the gate and GPT-6.2 Sol as the filter, both inputs were rejected after three repairs, for about $35. Each took nearly an hour and a half. Each passed the gate four times, and the filter refused each four times.

The fault was ours. A rubric could have at most three decisive criteria, and the judge of the gate wanted nothing among them but the main decision. The filter refused every rubric with which work with a wrong main result, or with a recommendation that does harm, could still get 80 percent. With more questions than decisive criteria it could always find one. So the two asked for opposite things. The first task of the default author was refused for this too, and we stopped that run after 57 minutes and about $12. Now the main result of each question is decisive for all of them, and a penalty for harmful advice can be. A rubric can have up to eight decisive criteria. The finished task has six.

**Before that,** earlier versions ran on these two inputs and two others, for about $64, and none passed all steps. They are the reason why a wrong main decision gives no reward, why each question and each file has a least share of the points, why code only shows the grader where to look, and why work that is right but lacks a part is no finding in step 6.

## Add an input

Make a folder in `items/` with a document (PDF, Word, Excel, CSV, Markdown or text) of up to about 40 pages, and an `item.json` like the others. Or give the address and the SHA-256 of the document in `source`, and `uv run fetch.py` downloads it and keeps only the `pages` that you name. The document becomes part of the task, so its licence has to let you share it.

## Licences

The documents are not in this repository. Each `item.json` says where its document comes from, which pages we took, and its licence. Both are works of the United States government: a [Quarterly Banking Profile](https://www.fdic.gov/quarterly-banking-profile) of the FDIC, and an audit of the Inspector General of the General Services Administration. The offices, people and other documents that the pipeline adds are invented.

This page includes information from the O*NET 31.1 Database by the U.S. Department of Labor, Employment and Training Administration (USDOL/ETA). Used under the CC BY 4.0 license. O*NET® is a trademark of USDOL/ETA. The occupations in `items/` were shortened.
