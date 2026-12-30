# Testing

Which tests we have, and when a new one is worth adding.

| Suite | What it is | When it runs |
| --- | --- | --- |
| `tests/core` | The behaviour that makes minicomb minicomb. | Always. A test that passes on `main` must keep passing. |
| `tests/unit` | Details that the core suite does not reach. | Always. Must pass. |
| `tests/live` | Real services and real money. | Only when asked. |

## The core suite

The core suite is our definition of done, so it only means something if nobody bends it.

- Implement until the tests pass. Never edit, skip or delete a core test to get there, and never write code that recognises a test.
- If a core test contradicts the specification or cannot pass, leave it failing and say why in your pull request. Changing it takes its own pull request, with approval from the maintainer, who is a person. The body then has the line `Core suite change approved by: <name>`, and CI refuses the change without it. Only add that line after the approval.
- Adding a core test is fine when a new behaviour is one that pipeline authors will rely on. It is rare.

`tests/support` and `tests/conftest.py` hold the fakes and fixtures that the core suite uses. They count as part of the suite.

A fake sandbox runs real commands on your computer, so each has a [box](../../tests/support/box.py), a process namespace of Linux, and pytest runs in one too. A test can end only what is in its box, and what it leaves behind ends with it. If your computer does not allow this, pytest says how to change that, and does not run. A Mac has no such boxes, so there the tests that leave a program behind are skipped.

Each core test with a `world` runs once for each way to keep an item's history: `copies` on this computer, and `machine`, where a simple history stands for one on a machine. The third, `layers`, is the real one on a machine. It needs root, mounts file systems and changes the network, so run it only on a Linux machine that nobody needs afterwards:

```sh
sudo MINICOMB_THROWAWAY=1 .venv/bin/python -m pytest -k layers tests/core tests/unit/test_layers.py tests/unit/test_interruptions.py
```

If Docker runs there, let the machine forward for others too, with `sudo iptables -P FORWARD ACCEPT`. The CI job `layers` does the same. A test that needs what only the fake sandbox has, and is not about the history, says so with `@on_fakes`.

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

Some live tests need only Docker, so they need no key and cost nothing: those of the `docker` sandbox provider, and those that run the real program of each harness with a scripted model. The CI job `docker-live` runs them when a file that matters to them changes, and for every [release](../../.github/workflows/release.yml). It does not block a merge, but find out why it failed before you merge.

## When to write a test

Write one when you can finish this sentence: "without this test, someone could break ... and not notice". Then check that no test covers it already.

- **Test what a user can see.** Go through the public interface. A test that has to change when the code is reorganised is testing the wrong thing.
- **One behaviour, one test.** Name it as a sentence: `test_a_rejected_loop_leaves_the_workspace_as_it_was`.
- **A bug gets one test,** at the level where a user would meet it. Watch it fail before you fix the bug.
- **Prefer a real thing to a fake.** Use real folders, real processes and a real local HTTP server. Fake only what costs money or needs the network, and fake it by implementing its protocol.
- **Use one table for many cases of one rule,** with `parametrize`.

Do not write a test that:

- repeats the code, such as checking a default value or the text of a prompt;
- checks that a function was called, rather than what came of it;
- covers a case that the types already rule out;
- covers again what a core test covers.

Delete a test when the behaviour it pins is gone or another test pins it. If a pull request adds much more test code than code, its description says why.

Tests must not depend on order, on the time of day, on the network, or on the machine's own settings. None sleeps for more than a fraction of a second.
