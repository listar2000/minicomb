# Examples

Whole pipelines, most of which follow a process that a lab has published. They use only the public names of minicomb, so you can copy a folder and change it. Start with the cloud task ideas, because that pipeline has a single step.

| Pipeline | What it makes | Inputs | Source |
| --- | --- | --- | --- |
| [Cloud task ideas](cloud-task-sourcing/README.md) | Ideas for tasks, from questions about how real systems fail. | 1 | Ours |
| [Business SQL](business-sql/README.md) | Tasks in which one query to a messy database answers a manager's question. | 2 | NVIDIA, [data for Nemotron 3 Super](https://docs.nvidia.com/nemo/datadesigner/latest/dev-notes/text-to-sql-for-nemotron-super) |
| [Filing research](filing-research/README.md) | Tasks in which a question leads through the reports of two listed companies. | 2 | Chroma, [Context-1](https://www.trychroma.com/research/context-1) |
| [Business apps](business-apps/README.md) | A small working copy of a company's app, and up to ten tasks for somebody who works with it. | 2 | Snowflake and UNC-Chapel Hill, [Agent World Model](https://arxiv.org/abs/2602.10090) |
| [Feature rebuilding](feature-rebuilding/README.md) | Tasks in which the solver builds a feature again that was taken out of an open-source project. | 2 | Xiaomi, [CodeMidas](https://arxiv.org/abs/2609.22068) |
| [Thread mining](thread-mining/README.md) | Broken machines, from the few threads of a forum that are worth it, which a [decider](../docs/write/deciders.md) finds. | 40 | Ours |
| [Terminal tasks](terminal-tasks/README.md) | Tasks in which the solver repairs a machine, from questions on Server Fault. | 2 | MiniMax, [M2](https://arxiv.org/abs/2605.26494), and [SETA](https://arxiv.org/abs/2607.10891) |
| [Office work](office-work/README.md) | Tasks in which a manager asks for a memo or a workbook that rests on a real document. | 2 | Reflection AI, [Beam](https://arxiv.org/abs/2611.26358) |

In each folder, `inputs.json` lists the inputs, and the README has the command, what one input costs, and how to make more. Every README follows [one template](TEMPLATE.md). Most examples have a `NOTES.md` with the details.

Each finished Harbor task is a folder of its own, `task-<name>-<id>/`, that needs nothing beside it. The ID comes from its files, so you can put the tasks of many runs into one folder. Cloud task ideas and Thread mining end before that, with an idea and with a rebuilt problem.
