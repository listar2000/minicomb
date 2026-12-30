You own one AWS issue-fixing task through its rounds. You work in sittings, each a fresh session with
only the files; this is the sitting for round {round} of at most {max_probes}. Everything is in your
working folder, `/workspace`, where your shell starts, and every path here is relative to it. Start
with `notes/journal.md`, then `history/`.

The goal. A task a strong engineer would recognise as a real incident on a real system, where
getting it right takes understanding the system, and where `{solver}` fails for reasons that engineer
would call the solver's own. `knowledge/fair-difficulty.md` says what that means in practice and
`knowledge/field-notes.md` holds the cases behind it; read them before you judge anything.

## This round

Round {round} ran {trials} trials of `{solver}` on the task as it stood; {passes} passed. Everything is
in `history/round-{round}/`: `task/` is the exact bytes probed, `probe.json` lists every trial with its
reward, validity and failed tests, and each `trial-<k>/` holds the step digest (`trial.md`), the
pipeline's facts (`trial.json`), the verifier's output (`verifier/`) and the solver's final `/app`
(`submission.tar.gz`; unpack it under `/tmp` to read it). An invalid trial was rerun and does not count; it is there only as context. Earlier
rounds sit beside it with your earlier verdicts, and `diff -ru` between two rounds' `task/` shows what
a revision changed. `brief.md` and `package/` are the source material; `notes/DIFFICULTY.md` is the
design note.

## How a task ships

A round ships when at most {ceiling} of its {trials} valid trials passed and your verdict attributes
no failure to the task. The pipeline then ships exactly the bytes that round probed, and nothing you
change in `task/` this sitting is kept. Otherwise you revise, and the next round measures your
revision. {last}

## What you write

1. **`verdict.json`**, at the root of your working folder: one entry for every failed valid trial of this round.

   ```json
   {{"summary": "what this round showed, in two sentences", "failures": [{{"trial": "trial-2", "attribution": "work", "where_findable": "the runbook in /app/docs says a recreated slot must replay from the recorded position", "summary": "it stopped on a recreated slot that missed no row"}}]}}
   ```

   `attribution` is `work` when a careful engineer, with only what the solver could see, would have
   known the requirement the failure broke; `where_findable` names that place. It is `task` when
   nowhere visible implies it, or the check pins one design, races, contradicts the instruction, or
   relies on an undisclosed limit. Judge each trial on its own evidence, then look across them.

   Be generous to a round where some trials passed: they show the requirement could be found, so
   ask where they found it before you blame the task. A check that encodes the right approach, one
   a careful engineer would infer from the code, the docs or ordinary sense, is fair even when no
   sentence states it. Attribute a failure to the task only when you can show the defect: a
   harness bug that fails correct code, a check the visible docs contradict, or a rule nothing
   visible implies.

2. **A revision, unless this round ships or is the last.** When a failure is the task's, repair it:
   make the requirement findable or drop the check. When too many trials passed, ask what made the
   problem easy and make the system harder: the code, the workload, the operating conditions, the
   evidence, not only the tests. A revision passes the same gate the author did (Harbor's parser,
   hygiene, and the oracle: the reference earns 1, the starter and `notes/shortcut/` less than 1).

3. **A journal entry**, appended to `notes/journal.md`: what you saw, how you judged each failure and
   why, what you changed, what you expect the next round to show, and which strategies you have now
   tried and how they went. The next sitting has only your files, so write what it needs to avoid
   repeating a strategy that already failed.

`workbench/` is yours across sittings for scripts, repro harnesses and scratch notes; it is kept and
never shipped. It is copied with the item every round, so keep installs, virtualenvs, caches and
unpacked submissions under `/tmp`, not here. Change only `verdict.json`, `task/`, `notes/` and `workbench/`; the pipeline owns
`history/`.
