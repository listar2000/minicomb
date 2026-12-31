# Testing

Which tests we have, and when a new one is worth adding.

| Suite | What it is | When it runs |
| --- | --- | --- |
| `tests/core` | The behaviour that makes minicomb minicomb. | Always. A test that passes on `main` must keep passing. |
| `tests/unit` | Details that the core suite does not reach. | Always. Must pass. |
| `tests/live` | Real services and real money. | Only when asked. |

`uv run pytest -n auto tests/core tests/unit` runs all of the first two, with a test on each processor.

## The core suite

The core suite is our definition of done, so it only means something if nobody bends it.

- Implement until the tests pass. Never edit, skip or delete a core test to get there, and never write code that recognises a test.
- If a core test contradicts the specification or cannot pass, leave it failing and say why in your pull request. Changing it takes its own pull request, with approval from the maintainer, who is a person. The body then has the line `Core suite change approved by: <name>`, and CI refuses the change without it. Only add that line after the approval.
- Adding a core test is fine when a new behaviour is one that pipeline authors will rely on. It is rare.

`tests/support` and `tests/conftest.py` hold the fakes and fixtures that the core suite uses. They count as part of the suite.

A fake sandbox runs real commands on your computer, so each has a [box](../../tests/support/box.py), a process namespace of Linux, and pytest runs in one too. A test can end only what is in its box, and what it leaves behind ends with it. If your computer does not allow this, pytest says how to change that, and does not run. A Mac has no such boxes, so there the tests that leave a program behind are skipped.

Each core test with a `world` runs once for each way to keep an item's history: `copies` on this computer, and `layers` on a machine. The second needs root, mounts file systems and changes the network, so run it only on a Linux machine that nobody needs afterwards, as the CI job `layers` does:

```sh
sudo MINICOMB_THROWAWAY=1 .venv/bin/python -m pytest -n auto -k layers tests/core tests/unit
```

A test that is not about the history, and needs what only the fake sandbox has, says so with `@on_fakes`. One about a machine that gets lost says `@only_layers`.

## Live tests

They need real keys, so put these in `.env`, which Git ignores. A test whose variables are missing is skipped.

| Variable | What it is |
| --- | --- |
| `AI_GATEWAY_API_KEY` | For the tests that call a model on Vercel AI Gateway. |
| `AWS_BEARER_TOKEN_BEDROCK` | For the tests that call a model on Amazon Bedrock, in the region `us-east-1`. |
| `MODAL_TOKEN_ID`, `MODAL_TOKEN_SECRET` | For the tests that create Modal sandboxes. |
| `SAIL_API_KEY` | For the tests that create Sail sandboxes. |
| `MINICOMB_LIVE_MODEL` | The ID of the model to call, as Vercel AI Gateway names it. Choose a cheap one that can use tools and JSON schemas. It has to be a Claude model for the test of `claude-code`. |
| `MINICOMB_LIVE_BEDROCK_MODEL` | The same for Amazon Bedrock, such as `us.moonshotai.kimi-k3.1`. It has to be a model that [an LLM can use there](../providers/bedrock.md#llms). |
| `MINICOMB_LIVE_SANDBOX` | A sandbox provider of your own to test, as `package.module:Class`. Leave it empty to test only the built-in ones. |
| `MINICOMB_LIVE_HARNESS` | The same for a harness of your own. |

```sh
uv run --env-file .env --all-extras pytest tests/live
```

Some live tests need only Docker, so they need no key and cost nothing: those of the `docker` sandbox provider, and those that run the real program of each harness with a scripted model. The CI job `docker-live` runs them when a file that matters to them changes, and for every [release](../../.github/workflows/release.yml). A merge does not wait for it. So when it runs for your pull request, merge or turn on auto-merge only after it has passed on the latest commit.

## When to write a test

Each test costs everyone who changes the code after you, so ask four questions first:

1. **Could someone who uses or builds minicomb notice what it catches?** If not, write nothing. This rules out a default value, the text of a prompt, a name that was removed, what the types already exclude, and that a function was called. If you only want to see that your change works, try it and don't commit the test.
2. **Does our code decide the result?** If a model decides it, such as whether a prompt works or a pipeline makes good items, no test can tell. Run the pipeline for real while you develop, and write in the pull request what came out. A scripted model only repeats what its script says. It is right where the test is about the machine around the model: loops, retries, versions, resuming.
3. **Does a test already fail when you break it?** Break the code and look. If one fails, you are done.
4. **Can a test that we have take it?** Add a row to its `parametrize` table, or replace it with one that covers both.

Only then write a new test, in the file whose first line says that it owns the behaviour. A new file is for a new area, never for a pull request.

- **Test what a user can see,** through the public interface. A test that has to change when the code is reorganised is testing the wrong thing.
- **One behaviour, one test.** Name it as a sentence: `test_a_rejected_loop_leaves_the_workspace_as_it_was`.
- **A bug gets one test,** at the level where a user would meet it. Watch it fail before you fix the bug.
- **Prefer a real thing to a fake.** Use real folders, real processes and a real local HTTP server. Fake only what costs money or needs the network, and fake it by implementing its protocol.
- **The test of an example calls its checks and its grader directly,** on a small folder. It never scripts agents, judges or trials to play the pipeline.

Tests must not depend on order, on the time of day, on the network, or on the machine's own settings. None sleeps for more than a fraction of a second.

`scripts/check_tests.py` holds a pull request to this in CI:

- An example's test that scripts a model or trials is refused.
- If there are more new test functions than removed ones, the description names each new one and says what would break without it.
- If the tests grow by more than 100 lines and by more than the code, a line in it begins with `Tests grew:` and says why.
- If an example changes, or the code that runs agents, a line begins with `Real run:` and says which item ran and how it ended, or why none was needed.

## When to remove one

Delete a test when the behaviour it pins is gone, when another test pins it too, or when the first two questions above would rule it out today.

Before each release, prune the tests of one area. Whoever does it has written none of them. Plant a bug that a test is there to catch: if only this test fails, it stays; if others fail too, merge them or delete the weaker one; if none fails for any bug, repair or delete it. In the end someone else plants bugs of their own, and a test comes back if one that was caught before gets through. There is no limit on the size of the suite and no goal for its coverage, because both make people work for the number.
