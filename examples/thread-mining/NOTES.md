# Notes on Thread mining

For a reader who wants more than [the overview](README.md): what our run made, how far one can trust the decider, and where the threads come from.

## What our run made

On 2026-12-31, with the default models and the 40 threads of [`inputs.json`](inputs.json), in 12 minutes:

| Step | Threads | Cost |
| --- | --- | --- |
| Rejected by the decider alone | 31 of 40 | $0.001 for all 40 |
| Read by the LLM | 4, of which it rejected 2 | $0.12 |
| Rebuilt | 7 of 7, six of them at the first attempt | $1.00 |

The costs are without the machines at Sail. These are the problems:

| Thread | What is wrong on the machine |
| --- | --- |
| [57596](https://serverfault.com/questions/57596) | A poll shows its results and cannot save a vote: the web server may write to the database, but not to its folder |
| [178236](https://serverfault.com/questions/178236) | Postfix does not start. Someone deleted its settings, and installing it again does not bring them back |
| [229454](https://serverfault.com/questions/229454) | A job deletes a large log, and the disk stays as full as before, because a service still has the file open |
| [294661](https://serverfault.com/questions/294661) | A job may not use `sudo`, because the rule for its folder lacks the slash at the end |
| [422723](https://serverfault.com/questions/422723) | A clean-up of old sessions takes too long, because it starts a program for each file |
| [748561](https://serverfault.com/questions/748561) | A web server may read a page, but not enter the home folder that it is in |
| [867830](https://serverfault.com/questions/867830) | A web server does not come up with the others, because it starts before names can be resolved |

We read all their scripts. Each problem has the cause that its thread names, in a small setting that the builder made up. For 57596, the judge sent two versions back before it accepted the third. In this run, `check.sh` ran only once before the repair. Now it runs twice, and the scripts of all seven pass that too.

The prompt for the builder has a warning about names, routes and firewalls. In an earlier run, a builder tried its own script, which changed how its machine resolves names, and so it lost the connection to its model.

## The decider beside an LLM

Can a decider take the place of an LLM here? On 2026-12-31, `typesafe-ai/jev-1.16.0` and `google/gemini-4-neon` both answered the three questions of the pipeline about the same 100 threads, drawn at random from the 2,981 below.

| The decider alone | Threads | The LLM would keep |
| --- | --- | --- |
| Rejects it, because one yes is at 0.3 or less | 79 | 1 |
| Is not sure | 14 | 4 |
| Keeps it, because each yes is at 0.7 or more | 7 | 5 |

The decider took one second and $0.0035 for all 100, and the LLM three minutes and $2.50. With the decider in front, the LLM reads 14 threads instead of 100.

- **The thread that only the LLM would keep** is [a Samba share that guests cannot open](https://serverfault.com/questions/137135). Its accepted answer begins with "I recall a problem like this. I think it was caused by". We ask for a repair that is not a guess, so the decider has a point.
- **Of the two that only the decider would keep,** one is a question of how to set something up, so the LLM is right. In the other, the answer is general advice.
- **This is a small sample.** The LLM keeps only 10 of the 100 threads, it is no judge of what is right, and nobody has labelled them by hand. Do the same with your own texts before you trust a limit.

## Where the threads come from

They are chosen by the rules of [Terminal tasks](../terminal-tasks/NOTES.md#where-the-threads-come-from), from a public dump of Server Fault: an accepted answer, a score of at least 10, not too long, and a tag about terminal work. That page says where to download the dump and how to unpack it. This makes an input file with all 2,981 threads that pass:

```sh
python ../terminal-tasks/threads.py serverfault/ threads/
python to_inputs.py threads/ > all.json
```

The decider reads all of them for about ten cents. But more than 300 may be rebuilt, at about $0.14 each, so begin with a part of the file.
