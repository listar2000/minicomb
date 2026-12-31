# Where these prompts come from

They are adapted from [chroma-core/context-1-data-gen](https://github.com/chroma-core/context-1-data-gen/tree/0685d48a2bb864972f5968a4d30fd44a47c3b554/agentic_search_data_gen/domains/sec), which is under the Apache License 2.0, as this repository is ([`LICENSE`](../../../LICENSE)).

Changed: the search tools are one command, the results are files, and the wording is shorter. The rules for the answer and for a question with one right answer are more exact, because code grades the answer.

Added: the clues say nothing that their chunks do not support, and they say as of when a fact holds. Together they fit one company, and a bridge singles out one. The clues have a limit in words. The verifier also copies out what contradicts a clue, and the collector lists such chunks. [`tried.md`](tried.md) is new.

`$name` stands for a value that [the pipeline](../pipeline.py) fills in, and `$$` for a dollar sign. [The draft checks](../checks.py) use [`verify.md`](verify.md) and [`verify-bridge.md`](verify-bridge.md). [`collect_one`](../evidence.py) uses [`collect.md`](collect.md) and [`verify-collected.md`](verify-collected.md) to look for the same fact elsewhere.
