<!--
The README of an example. Copy this file, keep the headings and their order, and delete these comments.

It is for someone who is curious what the pipeline does: at most 500 words, without the picture, the commands and these
comments, with one cost and one result. What only a few readers need goes into NOTES.md, and only there: a comparison
with the source, the results of several runs, licences. Someone who copied only this folder has to be able to run it.
-->

# Name

<!-- What the pipeline makes, from what, in two to four sentences. Then one real example of a task that it made. -->

## How it works

<!--
One picture of five to nine steps, as `flow.svg`: who does what, and what happens if it is not good enough. A step with
an outline can stop a task. Start from the picture of another example, which is plain text and brings a font for ASCII,
and change its `<desc>` too. Below it, at most three sentences that the picture does not say.
-->

![The flow in one sentence, for those who cannot see it](business-sql/flow.svg)

## Roles and models

<!-- Every role that has a model, also one that grades inside the finished task. Then how to change a model. -->

| Role | What it does | Default model | Setting |
| --- | --- | --- | --- |
| Author |  | `vendor/model` | `[agent.default]` |

## What else you can change

<!-- What an input is, how many `inputs.json` lists, and how to make more. The few numbers worth changing. Where the
sandboxes run. -->

## Run it

<!-- The keys, and what takes the place of `../..` in a copy of this folder. Then the commands: for Harbor on Sail,
`uv tool install "../..[harbor,sail]" --with "harbor[sail]"`, and without Harbor `uv tool install "../..[sail]"` or
`"../..[modal]"`, then `run` with `-i inputs.json`, `show` and `export`. Where the result is, how long one input takes and
what it costs. -->

## Source

<!-- Who published the process and where, why it is worth knowing, and in one sentence what is ours. Or: "Ours." -->

## Good to know

<!-- Two to five caveats that would surprise a user, the most important one first. -->
