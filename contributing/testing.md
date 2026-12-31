# Testing

Which tests we have, and when a new one is worth adding.

| Suite | What it is | When it runs |
| --- | --- | --- |
| `tests/core` | The behaviour that pipeline authors rely on. | Always. Must pass. |
| `tests/unit` | Details that the core suite does not reach. | Always. Must pass. |
| `tests/live`, with keys | Real services and real money. | Within the budget of the approved [proposal](review.md#the-proposal). |
| `tests/live`, with Docker | Real machines and the real programs of the harnesses, at no cost. | In CI, if a file that matters to them changes. |

When a change is meant to alter what the core suite holds, alter its tests in the same pull request. Fakes and fixtures are in `tests/support` and `tests/conftest.py`.

## The machine of the tests

A test with a `world` runs whole items, and an item needs a [machine](../docs/glossary.md#machine), on which root mounts file systems and changes the network. That would be your computer, so [`scripts/test.sh`](../scripts/test.sh) runs the tests in a container that is thrown away, and passes what you give it to pytest:

```sh
scripts/test.sh tests/core/test_loops.py -k patience
scripts/test.sh -n auto tests/core tests/unit   # all of both suites, with a test on each processor
```

It needs Docker with Linux 6.8 or newer. CI uses the same command.

`uv run pytest` runs the others without a container, and skips those with a `world`. Pytest then runs in a [box](../tests/support/box.py), a process namespace of Linux, so that a test can end only what is in there. If your computer does not allow this, pytest says how to change that, and does not run.

Mark a test as `long` if it takes ten seconds or more: it then begins before the others, so that they don't wait for it at the end.

The tests that do random work take a few seconds in a pull request, always with the same numbers, so that none fails by chance. [Each night](../.github/workflows/random.yml) they run for about 15 minutes with others.

## Live tests

Copy [`.env.example`](../.env.example) to `.env`, which Git ignores, and fill in what you have. A test whose variables are missing is skipped. These need a word:

| Variable | What it is |
| --- | --- |
| `TYPESAFE_API_KEY` | For a decider at TypeSafe. |
| `AWS_BEARER_TOKEN_BEDROCK` | For Amazon Bedrock, in the region `us-east-1`. |
| `MINICOMB_LIVE_MODEL` | The ID of the model to call, as Vercel AI Gateway names it. Choose a cheap one that can use tools and JSON schemas. It has to be a Claude model for the test of `claude-code`. |
| `MINICOMB_LIVE_OPENROUTER_MODEL` | The same for OpenRouter, with OpenRouter's ID. |
| `MINICOMB_LIVE_BEDROCK_MODEL` | The same for Amazon Bedrock, such as `us.moonshotai.kimi-k3.1`. It has to be a model that [an LLM can use there](../docs/setup/providers/bedrock.md#llms). |
| `MINICOMB_LIVE_SANDBOX` | A sandbox provider of your own to test, as `package.module:Class`. Leave it empty to test only the built-in ones. |
| `MINICOMB_LIVE_HARNESS` | The same for a harness of your own. |

```sh
uv run --env-file .env --all-extras pytest tests/live
```

When you add a harness or a provider, or take a new version of a harness, look at [which company answers](../docs/setup/providers/README.md#one-company-for-each-session), for each harness with each provider and for LLMs. A session under a wrong name fails nothing: it only costs more. These tests show it for each request, with what came from the cache. Choose a model that many companies run, such as GLM 5.3, because with only one they always pass.

```sh
uv run --env-file .env --all-extras pytest tests/live -k stays_with_the_company -rP
```

Mark a live test as `alone` if it counts all sandboxes, volumes or images, because the others run side by side.

### Tests that need only Docker

These are the live tests of the `docker` sandbox provider, and those that run the real program of each harness with a scripted model. The [workflow `Docker`](../.github/workflows/docker.yml) runs them when a file that matters to them changes. In a pull request, a test of the provider may run on only one of the two versions of Docker. On `main` and for a release, it runs on both.

**A merge does not wait for this workflow.** So when it runs for your pull request, merge or turn on auto-merge only after it has passed on the latest commit.

## When to write a test

If something can't be tested well, leave the test out, and do not add code to force one. Each test costs everyone who changes the code after you, so ask four questions first:

1. **Could someone who uses or builds minicomb notice what it catches?** If not, write nothing. This rules out a default value, the text of a prompt, a name that was removed, what the types already exclude, and that a function was called. To see that your change works, try it, without a test in the commit.
2. **Does our code decide the result?** Whether a prompt works or a pipeline makes good items is up to a model, so no test can tell. Run the pipeline for real while you develop, and write in the pull request what came out. A scripted model only repeats its script. It is right where the test is about what is around the model: loops, retries, versions, resuming.
3. **Does a test already fail when you break the code?** Then you are done.
4. **Can a test that we have take it?** Add a row to its `parametrize` table, or replace it with one that covers both.

Only then write a new test, in the file whose first line says that it owns the behaviour. A new file is for a new area, never for one pull request.

- **Test what a user can see,** through the public interface, so that the test stays when the code is reorganised.
- **One behaviour, one test.** Name it as a sentence: `test_a_rejected_loop_leaves_the_workspace_as_it_was`.
- **A bug gets one test,** at the level where a user would meet it. Watch it fail before you fix the bug.
- **Prefer a real thing to a fake.** Use real folders, processes and a local HTTP server. Fake only what costs money or needs the network, by implementing its protocol.
- **The test of an example calls its checks and its grader directly,** on a small folder. It never scripts agents, judges or trials to play the pipeline.

Tests must not depend on order, on the time of day, on the network, or on the machine's own settings. None sleeps for more than a fraction of a second.

In CI, `scripts/check_description.py` refuses an example's test that scripts a model or trials. It also asks for lines in the description that name each new test and what would break without it, or that begin with `Tests grew:` or `Real run:`. The [template](../.github/pull_request_template.md) says when each is due.

## When to remove one

Delete a test when the behaviour it pins is gone, when another test pins it too, or when the first two questions above would rule it out today.

Before each release, someone who has written none of them prunes the tests of one area. Plant a bug that a test is there to catch. If only this test fails, it stays. If others fail too, merge them or delete the weaker one. If none fails for any bug, repair or delete it. In the end someone else plants bugs of their own, and a test comes back if one that was caught before gets through. The suite has no limit on its size and no goal for its coverage, because people would work for the number.
