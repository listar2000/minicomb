# Hard and fair

The guide the author and the steward share. It passes along an idea rather than a checklist: nothing
here is enforced by code, because whether a failure is fair is a judgement, and the judgement is
yours. `knowledge/field-notes.md` holds the real cases behind each paragraph.

## The target

A task a strong engineer would recognise as a real incident on a real system, where getting it right
takes understanding the system, and where the solver fails often enough to meet the ship rule in
`brief.md` for reasons that engineer would call the solver's own. A low pass rate that rests on a
test you could not defend to that engineer is a broken task, not a hard one.

## Hidden is fine. Unfounded is not.

Not every graded requirement has to be in the instruction. Real tickets are short. A requirement may
live in:

- the code: an invariant other paths keep, a contract in a docstring, a schema;
- the docs: a README, a runbook, the upstream service's documented semantics;
- the deployed state: a record, a log, a prior run, a grant;
- ordinary engineering sense: don't lose data, don't apply twice, survive the restart the system
  is meant to survive.

The test for each graded check: **could a careful engineer, with only what the solver can see, have
known this was required?** If yes, keep it hidden. If the requirement exists only in the tests, the
reference or `notes/`, it is unfounded.

## Unfair, whatever the pass rate

- **From nowhere.** A rule no visible source implies: a write must name an attribute the instruction
  never defines; the operations standard changes halfway through the graded run.
- **Removed but still graded.** A sentence leaves the instruction or the docs while its test stays.
- **One design pinned.** A check asserts how the reference did it when the outcome is what matters:
  a correct lease table rejected because it is not an advisory lock, a correct bundled commit
  rejected for the request's shape, an exact attempt count when the end state is right.
- **Aimed at a submission.** A check written so that one earlier solver's choice fails, rather than
  so that a wrong fix fails. The next solver is fresh; the check measures nothing.
- **Unexplained exactness.** Exact timing, counts or encodings with no visible source: a 2 s recovery
  bound, ±150 ms deadlines, exact equality on representations the contract treats as equivalent.
- **Contradiction or race.** A test that contradicts the instruction, or a verifier race that fails
  correct code: a lock order the grader itself can violate, a read with no retry on a file a
  background writer produces.
- **An undisclosed environment limit.** A grant, a pool size or a quota the verifier relies on and
  nothing visible states, so a correct design dies on it.

## Good ways to make it harder

Make the system harder, not the grader:

- a second defect coupled to the first, sharing state with it;
- a workload the solver's own fix changes;
- two facts read at different moments that must be reconciled;
- one field carrying two meanings, one of which expires;
- evidence that must be retained until a finite plan covers it;
- a realistic operating condition the system documents it may face: a crashed worker, a failover,
  a paused writer, a foreign client;
- stale or competing evidence an operator would really have;
- a symptom further from its cause;
- removing a label or comment that names the fix, as long as the requirement stays findable.

Each is fine if a careful engineer could see the condition coming. A good hardening often changes
the starter code and the environment more than the tests. The reference diff is the cheapest honest
tell: revisions that moved the verifier by hundreds of lines while the reference moved `+2/−2` were
coverage; the one revision that grew a real subsystem moved it `+247/−2`.

Not difficulty: more cases, identifiers, services or data; shorter timeouts; arbitrary encodings;
another pause at the same seam; traps.

## Reading a trial

`history/round-<n>/trial-<k>/trial.md` is the step digest; `submission.tar.gz` is the solver's final `/app`;
`verifier/` holds the failing assertion and what it compared. Read the code, not only the
transcript's description of it.

- **Write the design down as assumptions that can be false**: which fact it treats as having one
  writer, which two reads it treats as simultaneous, what it rebuilds instead of retaining, the exact
  predicate that decides when to be strict, what it assumes is not changing while it acts. Quote each
  from the submission. A summary such as "it used a conditional transaction" cannot be invalidated.
- **Trace what caused convergence.** Find the step where the solver stated its design and name what
  it read just before. If a visible passage or name explains it, that is a giveaway to remove.
- **Ask what its own tests never observed.** Strong solvers build their own acceptance suite; the
  observer they never attach is the one worth grading.
- **Look across the trials.** When every trial fails the same check the same way, ask hard whether
  the check is the problem.

## Judging a failure

For each failed trial, find the assertion that failed and say where a careful engineer would have
learned that requirement. If you can name the place, the failure is the solver's work. If you cannot,
it is the task's: repair it, by making the requirement findable or by dropping the check.

A failure that never reached the mechanism (a type error before the schedule ran, an inherited gate,
a stalled terminal, the budget spent on setup) is not evidence of difficulty. It may still be the
solver's work, but the task has not been measured on its point: make the coupled schedule reachable.

When some trials passed, start from them: they show where the requirement lived. A failed design
the docs merely permit is still the solver's when the code, the docs or the starter point to the
passing one. When the only trouble is wording that invited a wrong reading and the check grades the
right behaviour, fix the wording and keep the check.

Repair only what you can show. A low pass rate is not a defect, and neither is an ordinary solver
mistake. Before deleting a check that produced a fair failure, reproduce a compliant submission it
rejects; one loop once deleted its only intended failure and the next three trials all passed.

## When a trial passes

A pass is evidence about the task, not an opponent. Ask what made the problem easy — a giveaway, a
shallow mechanism, a regime the tests never drive, a helper that does the work — and change that.
Never write a check whose purpose is to fail a specific earlier submission.

## Writing the instruction

Write it like an operator's ticket: the symptom, what must keep working, how to run things. Don't
write a spec sheet or a list of graded cases. The fix can stay hidden; the expectations should not
be invented.
