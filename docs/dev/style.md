# Style

How we write code in minicomb. Existing code that breaks a rule is a thing to fix, not a precedent.

Frameworks like this one usually go bad in the same way: each new pipeline adds an option, a special case and a wrapper, and nothing is ever taken out. Most of the rules below are there to stop that.

## Keep it small

- **No special case for one pipeline.** Code in `src/` never mentions or assumes a particular pipeline, model or dataset.
- **No option without a use today.** A new parameter, setting, class or hook needs a caller in the same pull request. "Someone may want it" is not a caller.
- **One way to do each thing.** Before you add a second way, remove the first.
- **Replace, don't wrap.** When something is wrong, change it. Do not put a layer around it. We have no users to protect from a changed interface yet, so there are no compatibility paths, aliases or deprecated names.
- **Delete what a change makes unused,** in that same change: code, tests, docs and settings.
- **Repeat a little rather than abstract too early.** Two similar places are fine. At the third, look for what they really share.

## Keep it plain

- **Functions first.** Use a class when there is state to hold. Do not use inheritance to share code. Protocols are for plug-ins.
- **Pass what is needed.** No service bags, no `**kwargs` passed through layers, no attributes set on someone else's object, no patching of libraries.
- **One module, one job.** When a module passes about 400 lines, ask whether it still has one job. When a function needs section comments, split it.
- **Put decisions where they can be tested on plain values,** and leave files, processes and the network at the edges.
- **Types say what is true.** Use a dataclass for a value with parts, a `Literal` for a fixed set, and never a dictionary whose keys are only known by reading other code.
- **Underscore for private.** Everything else is a promise. Prefer to promise little.

## Errors

- Choose the exception by what should happen next: `Reject` gives the item up, `TransientError` is retried, `SettingsError` is the user's mistake, anything else is a bug and fails the item.
- Catch an exception only where you can do something about it. Never catch one to log it and go on.
- Say what is wrong and what would work: `agent.writer: no such key "modle"; did you mean "model"?`
- Always release a sandbox with `async with` or `finally`. A forgotten one costs money.

## Async

- Never block the event loop. Copying a big folder or waiting for a process goes to a thread or an async call.
- Start tasks in a `TaskGroup`, so none outlives the code that started it.
- Every wait on something outside has a limit.

## Comments

A docstring tells a caller what they can rely on. A comment gives a reason that the code cannot show. If a comment says what the next line does, delete it or rename something.
