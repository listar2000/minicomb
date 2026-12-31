# Deciders

For anyone whose pipeline sorts, filters or routes many texts. This page says what a decider is good for, and how to use one well.

A decider is a decision model. It answers fixed questions about a text and writes nothing, so it is fast and costs far less than an LLM. You name it in the pipeline, and give it all your questions about a text at once:

```python
from minicomb import Choice, Decider, Reject, Score, YesNo, step

triage = Decider("triage")


@step(input="thread.md")
async def pipeline(ws):
    found = await triage.ask(
        await ws.read("thread.md"),
        {
            "scriptable": YesNo("Can a script solve it?"),
            "topic": Choice(
                "What is it about?", {"network": "", "storage": "disks and files", "other": "anything else"}
            ),
            "clarity": Score("How clear is the thread?", ["vague", "usable", "precise"]),
        },
    )
    if found["scriptable"].yes < 0.8 or found["topic"].choice == "other":
        raise Reject("not a fit")
```

| Question | What to read of its answer |
| --- | --- |
| `YesNo` | `yes`, how likely a yes is, from 0 to 1 |
| `Choice` | `choice`, the name of the most likely option |
| `Score` | `score`, from 0 for the first level to 1 for the second, and so on, also between two |

`probabilities` says how likely each option or level is. [The reference](../api/pipelines.md#class-decider) has the rules.

The settings say which model it is, as for an LLM:

```toml
[decider.default]
model = "openrouter:typesafe/jev-1.16"  # or "vercel:typesafe-ai/jev-1.16.0", or "typesafe:jev-1.16.0"
```

## Use it well

- **Your code sets the limit,** such as the `0.8` above. Try it on some texts whose answers you know. It belongs to one model, so choose it again when you change the model.
- **Send what is uncertain to an LLM or an agent.** A `yes` near 0.5 means that the model does not know. In [our comparison](../../examples/thread-mining/NOTES.md#the-decider-beside-an-llm), that was so for 14 of 100 texts, and an LLM disagreed about 3 of the other 86.
- **Give a `Choice` a way out,** such as `other`. Otherwise a text that fits nowhere gets one of the others.
- **Ask about what stands in the text.** A decider does not look anything up and gives no reasons. For a check whose problems an agent has to repair, use a [rubric](pipelines.md#rubrics).

The example [Thread mining](../../examples/thread-mining/README.md) begins with a decider: it reads every thread of a forum, an LLM reads those that it is not sure of, and an agent works on what is left.

If each text is an item, as there, minicomb reads many at a time. To ask about many texts within one item, use `asyncio.gather`, about 50 at once, in a [step](pipelines.md#steps) of its own. When that step has ended, `minicomb resume` uses its answers again. One that was cut off asks and pays for all of them again. The page of the item has one row for all that a decider answered in a step, and `minicomb show ITEM ATTEMPT` lists each answer.

## What it costs

`openrouter` and `vercel` say what each request cost. `typesafe` does not, so there minicomb [estimates it](../setup/providers/README.md#what-it-costs) from public prices. A decider pays only for what it reads, and its questions count too. The cost of a run is without the short question that [each decider gets](#which-providers-have-them) before the run starts.

## Which providers have them

| Provider | Deciders |
| --- | --- |
| [`openrouter`](../setup/providers/openrouter.md), [`vercel`](../setup/providers/vercel.md) | Yes, with the key that agents and LLMs use. Both have decision models of several companies, each with its own ID there. |
| `typesafe` | Yes, and nothing else. It is the service of the company that makes the Jev models. |
| [`proxy`](../setup/providers/proxy.md) | If the server takes TypeSafe's format at `<url>/systemone`, as [vLLM](https://docs.vllm.ai/en/v0.32.0/serving/online_serving/structured_decisions/) and [Ollama](https://docs.ollama.com/api/systemone.md) do |
| [`bedrock`](../setup/providers/bedrock.md) | No |
| [Your own plug-in](../setup/providers/custom.md#decision-models) | If it has the method `decide` |

To use `typesafe`, store its key once with `minicomb providers add typesafe`.

A run does not start with a decider on a provider that has none, or with an agent or LLM on `typesafe`. Before it starts, minicomb asks each decider one short question, so a wrong model or key shows at once. On a plug-in of your own, all of this shows only when an item first asks.
