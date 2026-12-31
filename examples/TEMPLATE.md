<!--
The README of an example. Copy this file, keep the headings and their order, and delete these comments.

It is for someone who is curious what the pipeline does, and it fits on about one page: at most 500 words without the
picture. What only a few readers need goes into NOTES.md beside it: a comparison with the source, the results of a run,
licences.
-->

# Name

<!-- What the pipeline makes, from what, in two to four sentences. Then one real example of a task that it made. -->

## How it works

<!--
One picture of five to nine steps, as `flow.svg` beside this file: who does what, and what happens if it is not good
enough. A step with an outline can stop a task. Start from the picture of another example, which is plain text inside
and brings its font for all characters of ASCII, and change its `<desc>` too. Write at most three sentences below it.
-->

![The flow in one sentence, for those who cannot see it](business-sql/flow.svg)

## Roles and models

<!-- Every role that has a model, also one that grades inside the finished task. Then how to change a model. -->

| Role | What it does | Default model | Setting |
| --- | --- | --- | --- |
| Author |  | `vendor/model` | `[agent.default]` |

## What else you can change

<!-- The inputs: what one is, how many `inputs.json` lists, and how to make more. Then the few numbers worth changing, and where
the sandboxes run. -->

## Run it

<!-- Start with `uv tool install "../..[harbor,sail]" --with "harbor[sail]"` for Harbor on Sail. Without Harbor use
`uv tool install "../..[sail]"` or `uv tool install "../..[modal]"`. Include `run` with `-i inputs.json`, `show` and
`export`. Say what the pipeline needs, where the result is, how long one input takes and what it costs. -->

## Source

<!-- Who published the process and where, why it is worth knowing, and in one sentence what is ours. Or: "Ours." -->

## Good to know

<!-- Two to five caveats that would surprise a user, the most important one first. -->
