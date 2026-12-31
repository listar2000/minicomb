# Notes on Issue fixing

For a reader who wants more than [the overview](README.md): the steps, how a task can end, and what a source package needs.

## The steps

1. **The author** reads the package and writes the service with its fault, the report, the repair and the tests, as [`author.md`](prompts/author.md) and the guides in [`knowledge/`](knowledge) tell it.
2. **Code tries the task** in real trials. The repair must pass the tests. The untouched service and a tempting wrong repair must not.
3. **The solver** tries the task three times. A try that says nothing about the task, for example because the solver's model stopped answering, is repeated.
4. **The steward**, a judge that may also revise, reads each failed try and says whether the solver or the task was to blame.

A version is accepted when at most two of the three tries pass and no failure is the task's fault. Otherwise the steward revises the task, and steps 2 to 4 start again, at most four times in all.

`history/` in the result has every version that was tried with the solver's work, and `notes/` has the author's notes.

## How a task can end

`status` in `record.json` says how it ended:

| Status | Meaning |
| --- | --- |
| `accepted` | Hard enough for this solver, and fair. |
| `failed_difficulty` | The solver still passed all three tries in the last round. |
| `failed_p0` | The last version still had a fault of its own. `reason` names it. |
| `failed_validation_incomplete` | Too many tries ended without a result, or the steward's verdict was not usable. |

## What a source package has

Give each package its own folder under `inputs/` and list that folder in `inputs.json`. The paths below are relative to that folder.

| Path | What it is |
| --- | --- |
| `package/report.json` | The research: how the real system works, how it fails, and at least one proposal for a task. |
| `package/data/` | Saved copies of the sources, such as the issue, the code and the patch. |
| `package/materials.json` | For each saved copy, its path, its address, and whether it is the issue, the implementation, a test or a patch. |
| `package/README.md` | A summary for people. |
| `package/record.json` | `{"accepted": true}`. Without it, the pipeline refuses the package. |

`report.json` needs `seed_id`, `source`, `mechanisms`, `invariants`, `failure_modes`, `opportunities`, `approximation` and `limitations`. [`brief.py`](brief.py) shows what it reads from each, and leaves out what is not there.
