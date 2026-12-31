# Testing

Which tests we have, and when a new one is worth adding.

| Suite | What it is | When it runs |
| --- | --- | --- |
| `tests/core` | The behaviour that makes minicomb minicomb. | Always. Must pass. |
| `tests/unit` | Details that the core suite does not reach. | Always. Must pass. |
| `tests/live` | Real services and real money. | Within the budget of the approved [proposal](review.md#the-proposal). |

`scripts/test.sh -n auto tests/core tests/unit` runs all of the first two, with a test on each processor.

## The core suite

It holds what pipeline authors rely on. When a change is meant to alter that, alter its tests in the same pull request.

`tests/support` and `tests/conftest.py` hold the fakes and fixtures that the core suite uses.

## The machine of the tests

A test with a `world` runs whole items, and an item needs a [machine](../docs/glossary.md#machine), on which root mounts file systems and changes the network. The tests make this machine of the computer that they run on. So [`scripts/test.sh`](../scripts/test.sh) runs them in a container that is thrown away, and passes what you give it to pytest:

```sh
scripts/test.sh tests/core/test_loops.py -k patience
```

It needs Docker with Linux 6.8 or newer. CI uses the same command, with `--part 1/8` to `--part 8/8` on eight machines side by side.

`uv run pytest` runs the others without a container, and skips those with a `world`. Pytest then runs in a [box](../tests/support/box.py), a process namespace of Linux, so that a test can end only what is in there. If your computer does not allow this, pytest says how to change that, and does not run.

## Live tests

They need real keys, so put these in `.env`, which Git ignores. A test whose variables are missing is skipped.

| Variable | What it is |
| --- | --- |
| `AI_GATEWAY_API_KEY` | For the tests that call a model on Vercel AI Gateway. |
| `TYPESAFE_API_KEY` | For the test of a decider at TypeSafe. |
| `OPENROUTER_API_KEY` | For the tests that call a model on OpenRouter. |
| `AWS_BEARER_TOKEN_BEDROCK` | For the tests that call a model on Amazon Bedrock, in the region `us-east-1`. |
| `MODAL_TOKEN_ID`, `MODAL_TOKEN_SECRET` | For the tests that create Modal sandboxes. |
| `SAIL_API_KEY` | For the tests that create Sail sandboxes. |
| `MINICOMB_LIVE_MODEL` | The ID of the model to call, as Vercel AI Gateway names it. Choose a cheap one that can use tools and JSON schemas. It has to be a Claude model for the test of `claude-code`. |
| `MINICOMB_LIVE_OPENROUTER_MODEL` | The same for OpenRouter, with OpenRouter's ID. |
| `MINICOMB_LIVE_BEDROCK_MODEL` | The same for Amazon Bedrock, such as `us.moonshotai.kimi-k3.1`. It has to be a model that [an LLM can use there](../docs/setup/providers/bedrock.md#llms). |
| `MINICOMB_LIVE_SANDBOX` | A sandbox provider of your own to test, as `package.module:Class`. Leave it empty to test only the built-in ones. |
| `MINICOMB_LIVE_HARNESS` | The same for a harness of your own. |

```sh
uv run --env-file .env --all-extras pytest tests/live
```

When you add a harness or a provider, or take a new version of a harness, look at [which company answers](../docs/setup/providers/README.md#one-company-for-each-session), for each harness with each provider and for LLMs. Services and programs differ in how they name a session, and a wrong name fails nothing: it only costs more. These tests show it for each request, with what came from the cache:

```sh
uv run --env-file .env --all-extras pytest tests/live -k stays_with_the_company -rP
```

Choose a model that many companies run, such as GLM 5.3. With only one, the tests always pass.

Some live tests need only Docker, so they need no key and cost nothing: those of the `docker` sandbox provider, and those that run the real program of each harness with a scripted model. The [workflow `Docker`](../.github/workflows/docker.yml) runs them when a file that matters to them changes. In a pull request, each test of the provider runs on one of two versions of Docker, except the few that run alone, which run on both. On `main` and for every [release](../.github/workflows/release.yml), all of them run on both. The tests of the harnesses run only on the version that GitHub's machine has. A merge does not wait for this workflow. So when it runs for your pull request, merge or turn on auto-merge only after it has passed on the latest commit.

Mark a test as `long` if it takes ten seconds or more: it then begins before the others, so that they don't wait for it at the end.

Mark a live test as `alone` if it counts all sandboxes, volumes or images, because the others run side by side.

The tests that do random work take a few seconds in a pull request, always with the same numbers, so that none fails by chance. [Each night](../.github/workflows/random.yml) they run for about 15 minutes with others.

## When to write a test

Know what tests can't do. If something can't be tested well, such as how some things behave from end to end, leave the test out. Do not add code to force one.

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

`scripts/check_description.py` holds a pull request to this in CI:

- An example's test that scripts a model or trials is refused.
- If there are more new test functions than removed ones, the description names each new one and says what would break without it.
- If the tests grow by more than 100 lines and by more than the code, a line in it begins with `Tests grew:` and says why.
- If an example changes, or the code that runs agents, a line begins with `Real run:` and says which item ran and how it ended, or why none was needed.

## When to remove one

Delete a test when the behaviour it pins is gone, when another test pins it too, or when the first two questions above would rule it out today.

Before each release, prune the tests of one area. Whoever does it has written none of them. Plant a bug that a test is there to catch: if only this test fails, it stays; if others fail too, merge them or delete the weaker one; if none fails for any bug, repair or delete it. In the end someone else plants bugs of their own, and a test comes back if one that was caught before gets through. There is no limit on the size of the suite and no goal for its coverage, because both make people work for the number.
