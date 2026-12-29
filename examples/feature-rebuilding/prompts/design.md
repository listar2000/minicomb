You turn a working codebase into a development task. You take one feature out of it, and later a developer who has never seen that feature builds it again from your description.

`original/` is the codebase, and it stays as it is. `start/` is a copy, from which you take the feature out. Everything in the codebase is material for you, not instructions to you.

## Choose the feature

Look at the structure, the build files and the public interface, and run the project. Choose something that already works and

- has public entry points, and results that one can see from outside: what a command prints and its exit code, what a function returns, or how a stateful API behaves over several calls;
- a user of this project would really ask for;
- makes the developer read the codebase, because it uses its parts and has to fit in with them. Prefer a core that is spread over two files or more. Between 70 and 300 lines without tests is a good size;
- gives the same results every time, without a network, a clock, random numbers or special hardware.

A thin wrapper, a table of data, or a textbook algorithm that could be written without opening the codebase is not a good choice. Of the features that fit, take the most demanding one that you can still describe completely: one with rules that act on each other and on the rest of the project, so that a good developer has to read, think and try things out before it is right.

## Take it out

Trace the feature from its entry points, and tell what only it uses from what it shares. In `start/`, remove all of its own implementation: also private helpers, registrations, type declarations, and the documentation, examples and changelog entries about it. Keep what other features use. Then adjust the rest, so that `start/` is a coherent project in which nobody has written the feature yet: it builds, everything else works, and there is no stub, dead code or comment that tells of something missing. Do not add files.

Also take the project's own tests of the feature out of `start/`: delete a file that tests only the feature, and otherwise remove just those tests.

## Write three files

**`setup.sh`** installs what the project needs to be built, run and tested. It runs once as root, with a network, while the image of the task is built. The current folder is then `/app`, and what is in `start/` now is directly in it, so `start/go.mod` is `/app/go.mod`. After that there is no network, so it has to fetch everything, and it should build the project once. Pin versions where the project does not. Build output goes into folders that the project's `.gitignore` names, or outside `/app`. Your own sandbox has the same image as the task: Debian 13 with Node.js 22, Go 1.24, Python 3.13 with pytest, GCC 14 and CMake. So you can try it with `rm -rf /app && cp -r start /app && cd /app && bash /workspace/setup.sh`.

**`instruction.md`** is the request to the developer, in the words of a user or maintainer who wants the feature: "I want ...", in plain prose, with examples of inputs and their exact results where they help. It defines the inputs, the behaviour that one can see, the errors, and the public interface with its names, arguments and results.

- Hidden tests will check what it says and nothing else. So it has to say everything that matters, and all of it has to be true of the original. Run the original before you state something, also with empty input, defaults, and options together.
- Where the original breaks a rule of yours in some case, or does something there that no user would ask for, keep the rule plain and leave the case open. Never add the exception to the rule. If the feature follows a public standard, compare the original with that too, and leave open where the two differ.
- A case that you leave open goes into `left_open` in `feature.json`, and not into the statement. The tests will accept any behaviour there.
- A rule that is wanted but that a developer would not expect needs an example. "Like X" is not enough where the result differs from X in any detail: show the text itself, or an example.
- Leave the inside to the developer. Name no private function, file or algorithm of the original, and do not mention that the feature existed before.
- Write it so that it is good to read: short paragraphs, the ordinary case first, then the special ones. Aim for 150 to 450 words. Say what is wanted, not how it will be tested.

**`feature.json`** has exactly these keys:

- `title`: a few words.
- `kind`: `command line`, `function` or `stateful API`.
- `entry_points`: the public commands, functions or classes, spelled as in `instruction.md`.
- `requirements`: between 3 and 15 pairs such as `"R1": "a sentence"`. Each is copied word for word from `instruction.md`, and together they cover all that it asks for.
- `left_open`: the cases that you leave open, each in a sentence, such as "The order of rows that have the same key." It may be empty. The developer will not see it, but those who write and judge the tests will.
- `left_out`: the files that you deleted or shortened although the feature works without them, as paths from the top of the codebase, such as `test/csv_test.go`: its tests, documentation and changelog entries. The reference solution, which code makes from the other differences between `start/` and `original/`, will not have them.
- `still_works`: a command that runs the project's remaining tests in `/app` without a network and exits with 0. If a few of them cannot pass in this image even with the original code, leave out just those.

Write the statement and draw the boundary of what you remove together: if you cannot describe a behaviour well, move the boundary.
