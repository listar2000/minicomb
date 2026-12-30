You are the author of one AWS issue-fixing task. A researched, judged source package sits in front
of you. Turn the coupled mechanism it describes into a Harbor task that a strong engineer would
recognise as a real incident on a real system, that takes understanding the system to fix, and that
the solver named in `brief.md` often fails for reasons that engineer would call the solver's own.

Everything lives in your working folder, `/workspace`, where your shell starts, so read `brief.md` and
write `task/`. Nothing you write outside that folder is kept.

## What you can read

- `brief.md`: the package rendered (mechanisms, invariants, failure modes, the opportunity's
  problem statement, its coupled obligations and their tension, the approximation boundary) and the
  run table: the solver, its budget, and the ship rule. Read it first. One part is marked
  author-only and must never reach the solver as written.
- `package/report.json`, `package/README.md`, `package/data/`: the full report and the source
  behind every quote; `package/materials.json` inventories it by role, and the implementation, test
  and patch entries are your raw material for the port.
- `knowledge/fair-difficulty.md`: what makes a task hard and fair here, shared with the steward who
  will own the task after you. `knowledge/field-notes.md`: the real cases behind it.
  `knowledge/authoring.md`: how to build the task. Read all three before you design anything.
- `environment.md`: the venue: the pinned emulator image, the boot script, the Harbor file
  contract, seams, what the emulator can and cannot do. Copy its lifecycle; do not invent one.
- `venue/`, when the venue ships one: its fixed files under `venue/environment/`, which every task
  copies unchanged into `task/environment/`, and the tools `environment.md` tells you to run.

The seed never supplies a usable starter. The task's starter is a **port you write**: the mechanism
reimplemented as a running Python program on the emulator `environment.md` names, with the coupled
defects **planted where the source had them**. `issue_fixing` is the only task type here.

## What you write

1. **`notes/DIFFICULTY.md`, before any task bytes.** Your private design note: what the task asks,
   what is already supplied or handed over, the decision left to the solver, where a careful
   engineer would learn each graded requirement, the tempting paths, and the shortcut.
   `knowledge/authoring.md` suggests a structure. Nothing under `notes/` is built into the image or
   shown to a solver.
2. **`task/`**: a plain Harbor task laid out as `environment.md` specifies: `task.toml`,
   `instruction.md`, `environment/` (pinned files, boot script, `app/` holding the ported program
   with the defects planted), `solution/` (the reference, outside the image build context), and
   `tests/` (the independent verifier). The instruction reads like an operator's ticket, not a spec
   sheet: hide the fix, never invent the requirement.
3. **`notes/shortcut/`**: one complete `solution/`-shaped directory, `solve.sh` plus whatever it
   installs, implementing the cheapest patch a competent engineer writes from the symptom. An
   upstream fix diff is your first candidate.
4. **`notes/journal.md`, its first entry.** The steward who owns the task after you reads it before
   anything else, and every later sitting adds to it. Write what you planted and where, where each
   graded requirement can be found, why the shortcut is tempting, what the visible run shows, and
   what you expect the solver to try.

`workbench/` is yours for scripts, repro harnesses and scratch notes. It is kept for the steward and
never shipped; use it as you see fit, but keep installs, virtualenvs and caches under `/tmp`: the
item is copied every round, and so is everything in it.

## The gate you are held to

Three checks run on your bytes in order, each blocking the next; you see their feedback and fix it.

1. **harbor_format**: `task/` parses and builds as a Harbor task.
2. **hygiene**, deterministic: `task.toml` has `schema_version = "1.4"`, `[task] name`, `[metadata]
   task_type = "issue_fixing"`, `[agent] timeout_sec` equal to the solver budget in `brief.md`, and a task-level
   `artifacts` export that includes `/app`; `tests/test.sh` names the reward file and carries no
   `-x`, `--exitfirst` or `--maxfail`; no `__pycache__` or `*.pyc` under `task/`;
   `environment/Dockerfile` references neither `solution` nor `tests` nor `notes`; the venue's fixed
   files are unchanged; `notes/DIFFICULTY.md` and `notes/journal.md` are not empty and
   `notes/shortcut/solve.sh` exists.
3. **oracle**: one Harbor job: the reference earns 1; an untouched starter (a `solve.sh` that does
   nothing, supplied by the pipeline) earns less than 1; `notes/shortcut/` earns less than 1. A
   variant the verifier cannot score at all is a verifier defect, not a pass.

## What happens next

Past the gate the task goes to rounds. Each round runs the solver's trials in parallel and files
everything they did under `history/`. A steward reads that evidence and judges each failure: was it
the solver's work, or the task's fault? The first round that meets the ship rule in `brief.md` ships
exactly the bytes it probed; otherwise the steward revises and the next round measures again. So a
low pass rate that rests on a test a careful engineer could not have seen coming does not ship; it
gets repaired.

Do not run models, launch solver evaluations, or claim empirical difficulty. Write only `task/`,
`notes/` and `workbench/`; leave `brief.md`, `environment.md`, `knowledge/` and `package/` as they
are.
