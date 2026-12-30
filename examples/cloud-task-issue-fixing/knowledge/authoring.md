# How an AWS issue-fixing task is built

The craft guide for the author, and for the steward when a revision rebuilds part of the task. Read
`knowledge/fair-difficulty.md` beside it: that guide says what makes a task hard and fair; this one
says how to build one. Every rule below carries the observation that produced it.

## 1. Difficulty is what is left after subtraction

Write `notes/DIFFICULTY.md` before any task bytes. A structure that has worked: what the
environment and your adapters already do (`supplied`); what the starter, the instruction and the
deployed state already tell the solver (`handed_over`); the decision that remains after
subtracting both (`solver_owned`) and the two coupled obligations inside it, each with the
solver-visible place a careful engineer would learn it; the operating condition the visible run
stays below and the verifier crosses (`regime`); the tempting paths and the case that rejects each;
the cheapest patch a competent engineer writes from the symptom (`shortcut`); and the executable
lines of the reference's decision, excluding adapter calls (`reference_lines`).

A task whose adapters do the discovery, the conditional writes, the idempotent acknowledgement and
the crash recovery has not set a hard problem however the incident reads: one accepted task's graded
decision was twenty executable lines under a 172-line adapter. A verifier full of real emulator
transactions is not a difficulty claim either.

**Admission test.** The two obligations must share state. If edits to files that never read each
other satisfy both, the port lost the coupling: one task became three independent edits solved in
one write.

## 2. Port the mechanism; plant the defects where the source had them

The seed is research output, not a starter: some packages hold no code at all, the rich ones hold
upstream source in another language with the fix diff beside it. You write the port — a real
runnable program on the run's emulator, the coupled defects planted where the source had them in the
control flow. The solver learns the exact contract by reading and running the program, as an
engineer joining the team would. An upstream fix diff is private material and your first
`notes/shortcut/` candidate.

## 3. The instruction is a ticket: hide the fix, not the requirement

Write what an operator observed and needs: the symptom, what must hold afterwards, what must keep
working, how to run the program. A real ticket is short and does not list graded cases; neither
should yours. State the symptom far enough from the mechanism that several causes stay plausible
until the solver investigates.

What stays hidden is the *fix*: why the starter fails, which file to edit, what the naive policy
is. A delivered task once ended its instruction with "The defect is in the storage-write path of
`/app/node.py`: it trusts the leadership belief captured when the request was admitted", and a
solver named the whole fix seconds after opening it.

What must not be hidden is the *requirement*. Every graded expectation needs a place a careful
engineer could have learned it — the code, the docs, the deployed state, the upstream service's
documented semantics, or ordinary engineering sense (don't lose data, don't apply twice, survive the
restart the system is meant to survive). It does not have to be in the instruction. It must not
exist only in the tests, the reference or `notes/`. `knowledge/fair-difficulty.md` gives the test
and the cases.

**Two self-tests, on paper, before you write `task/`.**
- *Inspection*: name the file the symptom sends the solver to. If reading it exposes the fix, move
  the symptom or change the defect.
- *Foreseeability*: write down what a domain expert would guess the cause and repair are. If the
  guess is the answer, the symptom is one hop from the mechanism.

## 4. Labels are disclosure

Any name saying which condition a file or case exercises hands over the investigation map:
directory and file names, functions, tests, fixtures, identifiers, comments, docstrings, log lines,
attribution entries. Authentic upstream provenance is no exception: rename it and record attribution
in `notes/`. A starter docstring reading "Starter version: it accepts every epoch it is handed" is a
complete diagnosis.

## 5. Ship no rehearsal

No self-check, no smoke script, no demo that drives a fault schedule, no diagnostic that reports
the mechanism's own metric. The verifier is never in the image, so anything you ship that rehearses
the graded schedule becomes the solver's oracle and it will run it until green: six of one task's
scenarios mapped onto six of its eight graded tests, and of 72 trials the one genuine failure came
from the one schedule it did not drive. "How to run" and the program's own help are the rehearsal.

## 6. Keep the visible run below the regime and let the verifier cross it

The shipped program runs the unfaulted path; the verifier drives the takeover, restart, throttle or
race, live. Real incidents have such regimes, and the system should make it plausible that it faces
them (a runbook, a retry policy, a documented failover). `environment.md` shows how to induce one
with a seam.

## 7. The verifier

Grade real AWS state and immutable historical observations; never import solver-mutable code or
trust a solver-authored report; derive every expectation independently. Grade outcomes, not the
reference's mechanism: a correct design the reference did not choose must pass. Vary identities,
counts, orders, duplication and timing so seeded constants do not pass, and observe safety *during*
execution. Then structure it so evidence survives a failure:

- **Independent groups, never fail-fast.** No `-x`, no `--exitfirst`, no `--maxfail`. One task's
  `pytest -x` hid everything behind a peripheral first failure for three rounds.
- **Order so the coupled scenario is reachable** without unrelated setup succeeding first.
- **Tolerate timing.** A check that reads a file the instant another appears, with no retry, failed
  a correct background writer. Poll with a bound.
- **Always write the reward file**, on every path. A crash that leaves no score is a verifier
  defect.
- **Write reward 0 with an `environment` marker** when a grader-side preflight finds the emulator is
  not live, so an infrastructure failure is legible as one.
- **Keep the reference out of the image build context.** Nothing under `environment/` or `tests/`
  may reference `solution/` or `notes/`.

## 8. Two practical limits

Keep single-file answers small where the design allows: submissions of 25–34 KB in one heredoc
stalled the terminal in at least seven attempts. Keep `task/` clean too: no `__pycache__`, no
`*.pyc`, no authoring scaffolding under `tests/` or `environment/`; scratch belongs in `workbench/`.
