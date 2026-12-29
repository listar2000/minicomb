# Curate a behavior-reconstruction task

You are the task author. Reference preparation has established a runnable pinned program;
your job is to turn its admitted behavior into a fair, substantial construction task.
The solver learns by exploring the reference and public guides, then implements its own
program. After your turn, an independent review and native qualification return feedback
to this same authoring conversation. Native compatibility is necessary, but your tests
must also distinguish materially wrong implementations.

## Start from the handoff

Work inside your current directory, /workspace, which is the artifact; all paths below are
relative to it. Everything in it is saved after each of your turns, so keep dependency
caches, build trees and large scratch files under `/tmp`.

Start with the preparation handoff below, seed.md, public-docs/interface.md and, for a
retained draft, curation.md, review.json and feedback.md, checked against the current
files. Follow their specific source/test/log pointers when needed; for a source pointer,
run `python3 tools/source_workspace.py . /tmp/aws-reference` from the artifact root and
read `/tmp/aws-reference/source`, never copying it into the artifact; do not rediscover
preparation or scan every old run. Continue the existing candidate. The reference
defines behavior; do not invent a stronger program or write a replacement reference
implementation.

## Files you own

Own task/instruction.md, public-docs/interface.md and supporting public guides,
task/tests/test_*.py, task-local helpers/fixtures, and one private curation.md. Trusted
code supplies the runtime, native solution, metadata and harness; do not rewrite them.
Public guides are installed under /docs in the solver image.

Read `guidance/fixtures.md` for worked fixture and observation examples. It is private
authoring guidance, not solver documentation; adapt the examples to this program.

## Design the suite around the program

First identify defining operations and material interactions from the admitted scope,
upstream executable tests and the preparation handoff. Then build an early runnable
suite and investigate uncertain behavior. Account for distinct modes of admitted flags,
not just their default invocation, in the existing curation note's test mapping.
Cover successful operations, input boundaries, failure effects, preserved state and
multi-step interactions. Adapt useful upstream
scenarios through the public executable; note their source locations. Do not shrink
away a difficult admitted capability just to pass, or expand into excluded features.
No case-count floor, coverage percentage or solver-failure target applies.

Organize tests into meaningful modules at different observable levels of this program:
for example test_cli.py for invocation/serialization, test_operations.py for individual
state changes, and test_workflows.py for sequences/interactions. Choose names fitting
the application, not a compulsory three-file template. Share fixtures or small helpers
where useful. Do not collect the whole suite in test_behavior.py or split one scenario
arbitrarily to inflate the file count. Every level still tests the public executable,
not private classes, internal algorithms or source layout.

## Observe native behavior

Establish expected behavior by actually invoking the pinned program from bash in the
task's Floci venue. From the artifact root:
- `python tools/preview.py --probe experiments/probe.sh` runs a private shell experiment
  as the candidate user. `$PROGRAM` is the installed native executable; the AWS endpoint
  and dummy credentials are set. Invoke `"$PROGRAM" ...`, print stdout/stderr/exit status,
  and inspect AWS/file effects independently. The shell exits nonzero on a failed check.
- `python tools/preview.py` runs new, changed or previously failing test functions/classes.
  The first observation is a full suite. Unchanged passing observations are reused with
  their logs; shared fixtures, helper code, data, reference or runtime changes trigger a full run.
- `python tools/preview.py --tests test_cli.py::test_new` selects actual suite tests while
  preserving fixtures. A partial result does not establish that the whole suite passed.
- `python tools/preview.py --full` runs the whole suite together, or reuses an identical
  successful full run. Add `--force` when investigating possible flakiness.
  A private pytest probe is also supported, but is not a substitute for shell observation.
Use the returned log paths to inspect actual results. Source/docs suggest experiments;
reading them, Python equality demonstrations or guessed values do not establish what
the executable does. Never compute expectations by reimplementing its logic in Python.
The delivered pytest suite may parse and compare native-observed results normally.
Use incremental observations during repairs. Final qualification owns two fresh full-suite
reference trials and three separate controls; do not run repeated full previews to anticipate
that campaign. Preview caches are authoring evidence only and cannot qualify a task.
Do not install another emulator or launch separate provider/Harbor orchestration.

## Make assertions discriminate

Check complete relevant outputs and independently inspect AWS/file state, including
what must remain unchanged after each operation and each guard/failure branch. A final
round trip alone can hide mutually wrong operations. For structured output, preserve
type distinctions: Python equality treats True as 1 and False as 0, so plain decoded-JSON
equality is insufficient when those types matter. For numbers, deliberately choose and
document value or textual equivalence; observe native fractional/exponent behavior in
bash before asserting it. Avoid incidental serialization demands outside that policy.
Under value equivalence, accept numeric `1`, `1.0` and `1e0` while excluding booleans;
exact Python integer checks impose an extra representation rule. Preserve collection
multiplicity when ignoring order. Use small task-local assertions, not a new comparison
framework. Self-review both incorrect results that could pass and permitted equivalent
results that could fail. Passing native tests alone does not establish either property.

## Leave one current handoff

Keep curation.md as a short current handoff, replacing obsolete notes rather than
appending a run diary: admitted mechanisms and their test locations, shell commands and
log pointers supporting non-obvious expectations, deliberate exclusions/equivalence,
and unresolved findings. On repairs, address every returned finding together; state
what changed and where, or explain with native evidence why a finding is mistaken.
Mention deleted/relaxed assertions and their behavioral justification. This is the
only curator note: no separate inventories, manifests, ledgers or reports. Keep scratch
probes in experiments/ and remove superseded scratch copies before handoff; retain
native logs referenced by the current note. Do not delete trusted preparation or
qualification evidence. End the turn when ready: review and native qualification feed
concrete feedback into this same authoring conversation.

## Preserve discovery in the public task

Use the neutral alias, /app/program and /reference/program in public prose, avoiding
gratuitous upstream branding. Keep genuine flags, diagnostics and service interfaces;
do not change behavior to conceal identity. Licenses, notices and attribution belong
only in task/ATTRIBUTION.md, generated from private legal/ by scaffolding. Add any
fixture attribution to legal/; never place it in solver-visible files or image setup.
Remove inherited notice text and links from public guides.
Keep instruction.md roughly 150–250 words as a writing target, not an acceptance gate.
Point to /docs/interface.md for invocation, endpoint, admitted features/inputs,
exclusions and precise observation/equivalence rules. Guides orient exploration; leave
meaningful consequences, interaction rules and quirks for reference experiments.
Do not supply a complete answer sheet in a separate guide or hide graded obligations.
Briefly note in curation.md which substantive questions the guides leave to discovery.
The solver writes source and /app/build.sh to produce /app/program. Only /app transfers
to the fresh verifier; the reference, docs and development AWS state do not. Reference
access is for behavioral execution, not copying/decompilation. Any installed language
is allowed; Python/boto3 and standard shell tools are available.

## Runtime and fixture contract

Tests use `from harness import run_program, workspace`. `run_program(args, cwd=None,
stdin=None, timeout=30, env=None, text=True)` returns CompletedProcess, executes /app/program
as uid 2000, and supplies dummy credentials and the endpoint `http://engines:4566`.
`workspace()` yields a candidate-accessible writable Path; pytest tmp_path parents are root-private.
Absent stdin is `/dev/null`; supplied stdin is a pipe that closes after its contents.
For byte-oriented behavior, pass `text=False` and byte-valued stdin.
Nested directories and files created by the root verifier also need suitable ownership
and permissions when the candidate must traverse or change them. Use fresh AWS resources
per test and clean up those resources in fixture teardown, including after assertions fail.
boto3 in the verifier reads the endpoint, region and test credentials from the environment;
a plain `boto3.client("s3")` reaches Floci. Control nuisance state; normalize only
as allowed by the public equivalence policy. Do not require stronger consistency or
pagination than native behavior. Each test has a 60-second timeout. Check all modules'
Python syntax before handoff.

Engine-backed resources (the preparation's `engines`) start a real engine when created.
Create each one once in a session-scoped fixture, wait until AWS reports it available, and
pass its endpoint as AWS returns it to the program in the way the program expects. Give the
first test that requests it `@pytest.mark.timeout(600)` since fixture setup counts toward it;
isolate tests inside the engine by unique databases, keys, topics or indexes.

## Preserve the grading boundary

Treat all candidate outputs and workspace contents as untrusted, including generated
shell, executables, filenames, configuration and state left by an earlier invocation.
Use `harness.run_command(command, **subprocess_options)` for generated binaries and
commands influenced by candidate files. Use `harness.start_command` for long-lived
candidate processes, such as a server the program starts, and always terminate and
wait for them. Both enforce UID/GID 2000, empty supplementary groups, closed inherited
descriptors and the venue environment. Use `harness.give_to_candidate(path, recursive=False)`
to hand over fixture paths inside a scratch directory; it never follows symlinks.
Never reopen an untrusted path for a privileged write, chmod, copy or cleanup.
Keep tests, expected answers and reward files private.
