# Filing research

This pipeline takes a listed company and writes a research task about its reports to the U.S. Securities and Exchange Commission (SEC). The solver gets clues that name nobody. It has to find the company they describe, use a fact about it to find a second one, and answer a question about that.

One of the tasks that it made asks: "On what date was Company B's newly recruited finance chief to take up the post?". The way there leads from Encompass Health, which opened a hospital in Florida, to Acadia Healthcare, which opened one there in the same year.

## How it works

![From a company to a Harbor task: one agent writes clues, code and a verifier check them, other agents find the second company, Harbor tries the right and the halfway answer, and a solver tries the task](flow.svg)

Code searches the reports with each sentence, as a solver would. If one search is enough to find the place, the clues are too direct. [The steps](NOTES.md#the-steps) explain how the pipeline tests each draft and builds the task.

## Roles and models

| Role | What it does | Default model | Setting |
| --- | --- | --- | --- |
| Author | The `explorer` writes clues and questions, the `bridger` finds the next company, and the `collector` finds other chunks with the same facts | `openai/gpt-6.2-sol` | `[agent.default]` |
| Verifier | Copies out the words that prove each clue and the answer, or contradict them | `google/gemini-4-neon` | `[llm.verifier]` |
| Solver | Tries the finished task | `deepseek/deepseek-v4.1-flash-1214` | `[agent.solver]` |

Change a model in [`minicomb.toml`](minicomb.toml), or for one run with `--set llm.verifier.model=vercel:vendor/model`.

## What else you can change

- **Inputs.** An input is a file with a company. Two are here, listed in [`inputs.json`](inputs.json). Copy one and name another of the 43 companies in [`companies.json`](companies.json), or change its `seed` to get another task. [The notes](NOTES.md#add-a-company) say how to add a company.
- **Tries of the solver.** `--set pipeline.tries=8`.
- **Where it runs.** On Sail by default. For Docker or Modal, change `[sandbox.default]` and `[service.harbor.options]`, and take `SAIL_API_KEY` out of `pass_env`. We have not tried them here.

## Run it

You need a key for [Vercel AI Gateway](https://vercel.com/docs/ai-gateway) and one for [Sail](../../docs/setup/sandboxes/sail.md). Run these commands from this folder.

```sh
uv tool install "../..[harbor,sail]" --with "harbor[sail]"
uv run index.py        # once, about six minutes: downloads the reports
export AI_GATEWAY_API_KEY=... SAIL_API_KEY=...
minicomb run pipeline.py:research -i inputs.json
minicomb show
minicomb export --to tasks/
```

A finished task is then in a folder such as `tasks/filings-1/task-filings-<id>/`. A solver may see this name, so it gives no company away. `research.json` beside it has them. With the default models, our five runs on Getty Realty took 8 to 12 minutes and cost $0.85 to $2.30 each.

## Source

Chroma trained and tested its search model [Context-1](https://www.trychroma.com/research/context-1) on such tasks, and published [the code](https://github.com/chroma-core/context-1-data-gen). We follow its part on SEC reports. The graded answer, and the test that one search is not enough, are ours. [The notes](NOTES.md) say where they differ.

## Good to know

- **The tasks are easy.** The solver passed all 16 tries on the four tasks of our main run and every try on the five tasks made with the default models.
- **A clue can be wrong.** Code tests that the verifier's quotes exist, not that they cover the whole clue. Nothing checks that the clues fit only one company.
- **Our main run had other models:** GLM 5.4 as the author and GPT-6.2 Sol as the verifier. [The notes](NOTES.md#what-one-run-made) have its results.
- **A finished task contains the reports.** Look at [their licence](NOTES.md#licences) before you pass one on.
