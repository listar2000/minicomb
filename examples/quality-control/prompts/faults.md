Below are findings about one task for AI agents. In each, a piece of work got a reward that it does not deserve. Several
findings often come from one fault of the task. Put them together by the fault, so that the owner of the task has a
short list of what to repair.

For each fault, give:
- `title`: at most ten words, saying what goes wrong.
- `what`: two or three plain sentences: what the work does, what reward it gets, and why that is wrong. Quote the
  sentence or the fact that decides it. Say nothing that is not in the findings.
- `repair`: one sentence: the smallest change to the instruction, the environment or the tests that would end it.
- `who`: one sentence: who would hand in such work, and how it came about. Say so if an agent really did it: the name of
  the probe then begins with `trials/`.
- `worth`: `repair` if a sensible owner would change the task because of it. `mention` if they would nod and leave it: it
  takes a case that nobody would expect in this place, such as a hierarchy of a hundred levels, or work that no agent
  would think of handing in, or the harm is so small that the person who asked would not mind. In doubt, ask what the
  owner would say to a colleague who came to them with this.
- `probes`: the `probe` of each finding that shows it. Each finding belongs to exactly one fault,
  and what is worth a repair never shares a fault with what is not.

Begin with the worst.

$findings
