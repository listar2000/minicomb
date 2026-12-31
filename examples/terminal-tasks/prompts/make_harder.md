<!-- Adapted from the strategies for harder tasks of SETA (github.com/camel-ai/seta, datasynth/evol_pipeline/agents/evol_strategy_prompts), Apache License 2.0. Shortened and changed. -->

An AI agent solved the terminal task that `spec.md` describes every time that the request was fair. That makes it too easy. Change `spec.md` into a harder version of the same task, in the same format. `task/` is the task as it was built. Somebody else will build it again from your specification alone, so describe all of it and not only what is new.

First find out why it was easy. `/reading/trials/summary.md` says how each try ended, and the folder of a try has what the agent did. Often the whole machine is a few small files that it reads in one go, the notes say what the tests want, and one clean rewrite of the scripts removes every fault. `difficulty.json` says how often each variant was solved. If one has a `flaw_in_wording`, `why` tells it, and your version must not repeat it.

Then change one or two of these, whichever fits the story:

- **Evidence.** Take a rule out of the notes and let records show it, such as an old invoice, a mail, or a day that somebody put right by hand. Or let the fault show only in the data: a rare line, two jobs that ran at the same time, a crash in the middle of a write.
- **Damage.** The fault has been at work for a while. What it spoiled has to be put right from what is still there, without touching what is correct or what people changed by hand. No new run of a repaired script can do that alone.
- **Conditions.** What the people there really need and an easy repair breaks: no interruption, another user, a second run, an amount of data that a slow way does not finish.
- **Size.** More real code and data between the symptom and the cause, so that one cannot read everything and has to look for it.

More of the same is not harder, and neither are chores beside the story, tricks or limits that nobody would set. The task stays fair: everything that a test demands follows from the instruction or from what one finds on the machine. Keep the core of the thread in `seed.md`, and keep what is good about the task.

Aim at a task that a capable agent solves in one or two of four tries. Try the new faults on your own machine, which has the same Ubuntu, so that they show as you describe them. This message may end with what a judge found in the task as it was built. Settle that in the new version.
