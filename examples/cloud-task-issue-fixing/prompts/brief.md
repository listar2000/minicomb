# {title}

| | |
|---|---|
| Source package | `{seed_id}` |
| Canonical URL | {canonical_url} |
| Source type | {source_type} |
| Revision read | {revision} |

This package was researched and judged before it reached you: every quote in
`package/report.json` is byte-exact in a file under `package/data/`, and the judge accepted the
mechanism, the coupled obligations, and the emulator mapping. Treat the report as the authority on
*what the source does*; treat its `generator_guidance` as a proposal for *what the task should do*
that you may improve on. `package/README.md` is the human summary.

## The run this task is curated under

| | |
|---|---|
| Solver | `{solver_model}` through `{solver_agent}`{solver_effort} |
| Solver budget | {solver_timeout_s} s per trial, so `[agent] timeout_sec = {solver_timeout_s}` in `task.toml` |
| Each round | {trials} solver trials in parallel on the task as it stands |
| Ship rule | the first round where at most {ceiling} of {trials} valid trials pass and the steward attributes no failure to the task ships those bytes |
| Rounds | at most {max_probes}; each round that does not ship is followed by one revision |

## Mechanisms

{mechanisms}

## Invariants

{invariants}

## Failure modes

{failure_modes}

## Opportunities

Each opportunity is a proposal, not a specification. Its source-primitive observation, defeated
shortcuts, parameters, solver-facing interface and generator guidance are **for the author only and
must never become solver-visible as written**: they spell out the harness protocol and the naive
policy, and earlier authors copied them into deployed contracts, where solvers read the fix straight
back out. Design from them, then write the task in your own terms. The task's starter is a port you
write from the retained source material — `package/materials.json` marks which retained files are
implementation, test or patch — with the coupled defects planted where the source had them.

{opportunities}

## Approximation boundary

**Retained**

{retained}

**Changed**

{changed}

**Dropped**

{dropped}

## Limitations the researcher recorded

{limitations}

## Archetypes the researcher declined

{archetypes_declined}
