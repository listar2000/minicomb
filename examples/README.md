# Examples

A catalog of whole pipelines, each with its prompts, checks, settings and one or two inputs. Most of them follow a process that a lab has published. They use only the public names of minicomb, so you can copy a folder and change it.

If you copy a folder outside the clone, replace `../..` in its `uv tool install` command with the path to the clone. Keep the extras in brackets.

If you are new here, start with the cloud task ideas, because that pipeline has a single step.

| Pipeline | What it makes | Source |
| --- | --- | --- |
| [Cloud task ideas](cloud-task-sourcing/README.md) | Ideas for tasks, from questions about how real systems fail. | Ours |
| [Issue fixing](cloud-task-issue-fixing/README.md) | Tasks in which the solver repairs a hidden fault in a small cloud service. It comes without an input. | Ours |
| [Program construction](cloud-task-program-construction/README.md) | Tasks in which the solver writes its own version of a command-line program for AWS. | Ours |
| [Business SQL](business-sql/README.md) | Tasks in which one query to a messy database answers a manager's question. | NVIDIA, [data for Nemotron 3 Super](https://docs.nvidia.com/nemo/datadesigner/latest/dev-notes/text-to-sql-for-nemotron-super) |
| [Filing research](filing-research/README.md) | Tasks in which a question leads through the reports of two listed companies. | Chroma, [Context-1](https://www.trychroma.com/research/context-1) |
| [Business apps](business-apps/README.md) | A small working copy of a company's app, and up to ten tasks for somebody who operates it. | Snowflake and UNC-Chapel Hill, [Agent World Model](https://arxiv.org/abs/2602.10090) |
| [Feature rebuilding](feature-rebuilding/README.md) | Tasks in which the solver builds a feature again that was taken out of an open-source project. | Xiaomi, [CodeMidas](https://arxiv.org/abs/2609.22068) |
| [Thread mining](thread-mining/README.md) | Broken machines to practise on, from the few threads of a forum that are worth it. It shows what a [decider](../docs/deciders.md) is good for. | Ours |
| [Terminal tasks](terminal-tasks/README.md) | Tasks in which the solver repairs a machine, from questions on Server Fault. | MiniMax, [M2](https://arxiv.org/abs/2605.26494), and [SETA](https://arxiv.org/abs/2607.10891) |
| [Office work](office-work/README.md) | Tasks in which a manager asks for a memo or a workbook that rests on a real document. | Reflection AI, [Beam](https://arxiv.org/abs/2611.26358) |

In each folder, `inputs.json` lists the inputs, and `minicomb run pipeline.py:<name> -i inputs.json` starts one item for each. Each finished task is a folder of its own, `task-<name>-<id>/`, that needs nothing beside it. The ID comes from its files, so you can put the tasks of many runs into one folder.

Issue fixing needs your own `inputs.json` and, like Program construction, puts `task/` beside `record.json`.

Each README follows [one template](TEMPLATE.md): what the pipeline makes, a picture of its flow, its roles and their models, what else you can change, how to run it, and the source. It also says how to make more inputs.
