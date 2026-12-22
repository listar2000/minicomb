Find out how a real system fails, and turn it into the idea for a programming task.

Start from the question and the links in `seed.json`. The task will run on one machine, against an emulator of AWS, and `emulator.json` says what that can do.

1. **Read.** Fetch the links, and follow them to whatever answers the question better: the code, the issue, the discussion under it. Prefer the people who had the problem over those who write about it.
2. **Keep.** Save each page or file you rely on in `sources/`, as plain text. The first line is its address. The rest is what it says, copied and not retold. For a long one, keep the parts that matter and mark each gap with `[...]`.
3. **Write `idea.json`.** Its format is in `idea.schema.json`. `story` tells the failure as it happened, and each step quotes the source that shows it. `task` moves the same failure to the emulator.
4. **Write `README.md`.** One page for a person who has a minute: what goes wrong, why it is hard to get right, and what the task would be.

A good task has an obvious fix that does not work. Think of that fix first. Then choose what the grader does to the solution, so that the fix fails every time and not only on a bad day.

Write only what a source says. Everything else belongs in `open_questions`.
