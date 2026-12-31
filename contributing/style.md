# Style

How we write code in minicomb.

Minicomb stays useful by staying small. Most of the rules below are there for that.

## Keep it small

- **No special case for one pipeline.** Code in `src/` never mentions or assumes a particular pipeline or model.
- **No early optimisation.** Build what is needed now, in a way that can be extended later. Do not build the extension yet.
- **One way to do each thing.** Before you add a second way, remove the first.
- **Replace, don't wrap.** When something is wrong, change it. Do not put a layer around it. Any release may break things, so there are no compatibility paths, aliases or deprecated names. If older records cannot be read any more, raise `FORMAT` in `engine/record.py`. The [release notes](writing.md#release-notes) say what changed.
- **Delete what a change makes unused,** in that same change: code, tests, docs and settings.

## Build only what is ours

Ours are the pipeline, the agents and checks in it, and the history of an item. Containers, processes, networks and file systems are not, and a home-made version works for the 80 percent that its author thought of. The rest is where the damage happens. When something is not ours and easy to get wrong, ask in this order:

1. **Can the need go away?** The safest code is none.
2. **Is there a tool whose whole job it is?** Use it for all of that job, as its authors meant it, and pin its version.
3. **Is there a blunt way?** End the whole box that you made, and make a new one. Never look for the parts of it that are yours, because a mistake then hits something else.

If all three fail, say in the pull request what can go wrong, and what it can reach when it does. "We make sure of it" is not an answer.

## Keep it plain

- **Functions first.** Use a class when there is state to hold. Do not use inheritance to share code. A protocol is for what minicomb only calls, and where one implementation can replace another, as with plug-ins. The one base class, `Service`, is for authors who get real behaviour from it: saving, retries, types and checks.
- **Pass what is needed,** as named arguments. A function's signature shows everything it uses, so do not forward `**kwargs`.
- **Types say what is true.** Use a dataclass for a value with parts, a `Literal` for a fixed set, and never a dictionary whose keys are only known by reading other code.
- **Underscore for private.** Everything else is a promise. Prefer to promise little. File names have no underscore: [the folders](architecture.md#the-folders) say which modules are private.

## Errors

- Choose the exception by what should happen next: `Reject` gives the item up, `TransientError` is retried, `SettingsError` is the user's mistake, anything else is a bug and fails the item.
- Catch an exception only where you can do something about it. Never catch one to log it and go on.
- Say what is wrong and what would work: `agent.writer: no such key "modle"; did you mean "model"?`
- Always release a sandbox with `async with` or `finally`. A forgotten one costs money.

## What the command line prints

People read it in a terminal, and agents read it through a pipe. [Command line](../docs/run/cli.md) shows the pages.

- **A page about many has numbers and names. A page about one has the text.** The page of a run says in a few words why an item stopped, that of the item says what each check found, and that of the attempt has all of it, with what was found first.
- **Columns line up.** Rows go through `in_columns` in `cli/text.py`: names on the left, numbers on the right, and three spaces between.
- **Say what is missing.** A text that is cut ends in `…`, and a list says how many it leaves out. Never cut an ID, a path or a command, and cut nothing on the page that is there to show all of it.
- **Offer no other command,** except in one dim line from a page to the one with more about a part of it. An error names the command that would have worked.
- **Colours and marks only repeat what the text says,** or what the order of the rows does.
- **`show --json` has what the pages say.** A new fact goes into both.
- **Look at it** before you ask for a review: in a real terminal, at 80 and at 200 columns, with one item and with a hundred, and through a pipe.
- **The README shows the page of an item as a picture.** When a change alters that page, `scripts/show_picture.py` draws it again, at the latest before the commit. Look at it, and at what the README says below it.

## Async

- Never block the event loop. Copying a big folder or waiting for a process goes to a thread or an async call.
- Start tasks in a `TaskGroup`, so none outlives the code that started it.
- Every wait on something outside has a limit.

## Comments

A docstring tells a caller what they can rely on. A comment gives a reason that the code cannot show. If a comment says what the next line does, delete it or rename something.

## Rules that a tool checks

`uv run pre-commit run --all-files` checks the code with Ruff and ty, and CI does the same. Nobody has to remember a rule that a tool checks, so when a bug shows a pattern that could come back, make it a rule. Take the first of these that can express it:

1. **A rule that Ruff has.** Search [its list](https://docs.astral.sh/ruff/rules/), and add the code to `select` in `pyproject.toml`.
2. **A function or module to stay away from.** Add it to `banned-api` in `pyproject.toml`. The message says what goes wrong and what to use instead. `os.chdir` is there because it once moved the folders of other items.
3. **A more exact type,** so that ty refuses the mistake: a `Literal` instead of a `str`, or two classes instead of one with optional fields. ty also has [rules](https://docs.astral.sh/ty/reference/rules/) that are off by default.
4. **A pattern in the text.** Ruff takes no rules of our own, so add a hook to `.pre-commit-config.yaml`. This one would refuse a `TODO` without an issue:

   ```yaml
   - id: todo-without-issue
     name: "A TODO names its issue, such as TODO(#12)"
     entry: 'TODO(?!\(#\d+\))'
     language: pygrep
     types: [python]
   ```

5. **A test that reads the code,** when the pattern depends on its structure. `tests/unit/test_folders.py` checks imports this way.

Watch the rule fail on the bug before you fix it. Then run it on all the code: each other place it finds is either the same bug or a reason to make the rule narrower.

For a single exception, write `# noqa: CODE` or `# ty: ignore[rule]` on the line, with the reason if the code does not show it.
