"""What items start from: the input file, the short ways to write one, and what a mistake in either says."""

import json
import traceback
from pathlib import Path

import pytest

from minicomb import SettingsError, step
from minicomb.engine.inputs import Entry, Needs, input_file, read_entries
from minicomb.engine.record import open_record
from minicomb.engine.runner import How, resume, run_pipeline
from tests.support.world import KEY

ANY = Needs("draw", "optional")
PROMPT = Needs("draw", "needed")
NO_PROMPT = Needs("draw", "refused")
FOLDER = Needs("draw", "optional", "repo/")
FILE = Needs("draw", "optional", "brief.pdf")

CONTRACTS = {"file": "briefs/contracts.pdf"}
CSVQ = {"folder": "repos/csvq"}


@pytest.fixture(autouse=True)
def here(tmp_path, monkeypatch) -> Path:
    for file in ("a.pdf", "b.pdf", "briefs/contracts.pdf", "repos/csvq/README.md", "repos/regexp-tree/README.md"):
        (tmp_path / file).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / file).touch()
    monkeypatch.chdir(tmp_path)
    return tmp_path


@pytest.mark.parametrize(
    ("prompts", "paths", "items"),
    [
        (["a cat"], [], [{"prompt": "a cat"}]),
        (["a cat", "a cat"], [], [{"prompt": "a cat"}, {"prompt": "a cat"}]),
        ([], ["a.pdf", "b.pdf"], [{"file": "HERE/a.pdf"}, {"file": "HERE/b.pdf"}]),
        (
            [],
            ["repos/csvq/", "repos/regexp-tree/"],
            [{"folder": "HERE/repos/csvq"}, {"folder": "HERE/repos/regexp-tree"}],
        ),
        (["Only the parser"], ["repos/csvq"], [{"prompt": "Only the parser", "folder": "HERE/repos/csvq"}]),
        ([], [], [{}]),
    ],
)
def test_what_was_typed_becomes_an_input_file(here, prompts, paths, items):
    written = json.dumps(input_file(read_entries(prompts, paths, None, ANY)))
    assert json.loads(written.replace(str(here), "HERE")) == {"items": items}


def test_a_path_in_an_input_file_starts_at_the_folder_of_that_file(here):
    file = Path("briefs/inputs.json")
    file.write_text(json.dumps({"items": [{"file": "contracts.pdf", "output": "é"}, {"file": str(here / "a.pdf")}]}))

    entries = read_entries([], [], file, ANY)
    assert [entry.path for entry in entries] == [here / "briefs/contracts.pdf", here / "a.pdf"]

    again = here / "again.json"
    again.write_text(json.dumps(input_file(entries)))
    assert read_entries([], [], again, ANY) == entries


@pytest.mark.parametrize(
    ("items", "needs", "problems"),
    [
        (
            [{"promt": "a cat"}, {"prompt": 3}, "a cat", {"file": ""}],
            PROMPT,
            [
                'item 1: there is no field "promt"; did you mean "prompt"?',
                'item 2: "prompt" has to be a string',
                'item 3: it has to be an object, such as {"prompt": "a cat image"}',
                'item 4: "file" is empty',
            ],
        ),
        (
            [{"file": "a.pdf/"}, {"file": "a.pdf/."}, {"file": "a\0/b.pdf"}, {"output": "é" * 128}],
            ANY,
            [
                'item 1: "file" ends with a slash, as only a folder can',
                'item 2: "file" ends with a slash, as only a folder can',
                'item 3: "file" has a NUL character in it',
                'item 4: "output" is longer than 255 bytes, so no folder can have that name',
            ],
        ),
        (
            [CONTRACTS, CONTRACTS, CSVQ, CSVQ, {}],
            ANY,
            ["item 3: it has a folder, and item 1 has a file; all items of a run need the same"],
        ),
        (
            [{}, {"prompt": "a cat", **CSVQ}],
            ANY,
            ["item 2: it has a prompt and a folder, and item 1 has no input; all items of a run need the same"],
        ),
        ([CONTRACTS | CSVQ], FOLDER, ["item 1: it has a file and a folder; put the file in the folder"]),
        (
            [{"file": "briefs/contract.pdf"}, {"folder": "briefs/contract.pdf"}, CONTRACTS],
            FILE,
            [
                "item 1: there is no file briefs/contract.pdf; did you mean briefs/contracts.pdf?",
                "item 2: there is no folder briefs/contract.pdf",
                "item 2: draw needs a file, for brief.pdf",
            ],
        ),
        ([CSVQ, {"file": "repos/csvq"}], ANY, ['item 2: repos/csvq is a folder; write "folder" instead of "file"']),
        (
            [{"output": "csvq"}, {"output": "tasks/csvq"}, {"output": ".."}, {"output": "csvq"}, {"output": "CSVQ"}],
            ANY,
            [
                'item 2: "tasks/csvq" is not a name; an output is one folder',
                'item 3: ".." is not a name; an output is one folder',
                ': items 1 and 4 both have the output "csvq"',
                ': items 1 and 5 have the outputs "csvq" and "CSVQ", which are the same folder on a Mac',
            ],
        ),
        ([{"prompt": "a cat"}, {}, {}], PROMPT, ["item 2: draw needs a prompt", "item 3: draw needs a prompt"]),
        ([{}, {"prompt": ""}], NO_PROMPT, ['item 2: draw takes no prompt; add the argument "prompt" to it']),
        (
            [{}, CSVQ, CONTRACTS],
            FOLDER,
            [
                "item 1: draw needs a folder, for repo/",
                "item 3: draw needs a folder, for repo/, and briefs/contracts.pdf is a file",
            ],
        ),
        # Not that it should say "folder", which draw would not take either.
        (
            [{"file": "repos/csvq"}],
            FILE,
            ["item 1: draw needs a file, for brief.pdf, and repos/csvq is a folder"],
        ),
    ],
)
def test_all_mistakes_in_an_input_file_are_named_at_once(items, needs, problems):
    Path("inputs.json").write_text(json.dumps({"items": items}))
    with pytest.raises(SettingsError) as error:
        read_entries([], [], Path("inputs.json"), needs)
    assert str(error.value).splitlines() == [
        f"inputs.json{problem}" if problem.startswith(":") else f"inputs.json, {problem}" for problem in problems
    ]


@pytest.mark.parametrize(
    ("content", "problem"),
    [
        ('{"items": [', "inputs.json: this is not valid JSON"),
        ('{"tables": []}', 'inputs.json has no "items"; to give it as an input, leave out -i'),
        ("[{}]", 'inputs.json has no "items"'),
        ('{"itmes": [{}]}', 'did you mean "items"?'),
        ('{"items": [{}], "name": "june"}', 'there is no field "name"'),
        ('{"items": {}}', "a list with at least one entry"),
        ('{"items": []}', "a list with at least one entry"),
        ('{"items": [{}], "items": [{}]}', 'inputs.json has "items" more than once'),
        ('{"items": [{}, {"file": "a.pdf", "file": "b.pdf"}]}', 'json, item 2: it has "file" more than once'),
        (None, 'inputs.json: there is no such file; did you mean "input.json"?'),
    ],
)
def test_what_is_not_an_input_file_says_why(content, problem):
    Path("input.json").touch()
    if content is not None:
        Path("inputs.json").write_text(content)
    with pytest.raises(SettingsError) as error:
        read_entries([], [], Path("inputs.json"), ANY)
    assert problem in str(error.value)


@pytest.mark.parametrize(
    ("prompts", "paths", "file", "needs", "problems"),
    [
        (
            [],
            ["a.pdf", "repos/csvq"],
            None,
            ANY,
            ["repos/csvq is a folder, and a.pdf is a file; all items of a run need the same"],
        ),
        (
            [],
            ["a.pfd", "", "b.pdf"],
            None,
            FOLDER,
            [
                "there is no file or folder a.pfd; did you mean a.pdf?",
                "one of the paths is empty",
                "draw needs a folder, for repo/, and b.pdf is a file",
            ],
        ),
        (
            ["a cat", "a fox"],
            ["a.pdf", "b.pdf", "c.pdf"],
            None,
            ANY,
            ["2 prompts and 3 paths: it is not clear which belong together; write an input file"],
        ),
        (["a cat", "a fox"], [], None, NO_PROMPT, ['draw takes no prompt; add the argument "prompt" to it']),
        (
            ["a cat"],
            [],
            Path("inputs.json"),
            ANY,
            ["inputs.json has all items of the run; leave out -i, or the prompts and paths beside it"],
        ),
    ],
)
def test_a_mistake_in_what_was_typed_is_named_as_it_was_typed(prompts, paths, file, needs, problems):
    with pytest.raises(SettingsError) as error:
        read_entries(prompts, paths, file, needs)
    assert str(error.value).splitlines() == problems


@pytest.mark.parametrize(
    ("place", "entry", "files"),
    [
        (None, CONTRACTS, ["input/contracts.pdf"]),
        (None, CSVQ, ["input/README.md"]),
        (None, {}, []),
        ("repo/", CSVQ, ["repo/README.md"]),
        ("./given/brief.pdf", CONTRACTS, ["given/brief.pdf"]),
        ("./", CSVQ, ["README.md"]),
    ],
)
async def test_an_input_is_where_the_pipeline_says(world, place, entry, files):
    @step(input=place)
    async def draw(ws):
        return await ws.files()

    state = await run_pipeline(draw, [Entry.of(entry)], world.out, world.settings)
    assert [item.ended["value"] for item in state.items.values()] == [files]


async def test_the_input_file_of_a_record_starts_a_run_with_the_same_outputs(world):
    """The copies of all folders have one name, and so the new items get other IDs."""

    @step
    async def draw(ws):
        pass

    given = [Entry(folder=Path("repos/csvq")), Entry(folder=Path("repos/regexp-tree"), output="input")]
    await run_pipeline(draw, given, world.out, world.settings)
    entries = read_entries([], [], world.out / "input.json", ANY)
    assert [entry.output for entry in entries] == ["csvq", "input"]
    await run_pipeline(draw, entries, world.folder / "again", world.settings)


def test_a_pattern_is_no_place_for_an_input():
    async def draw(ws):
        pass

    for place in (f"*{KEY}.pdf", f"!{KEY}/", f"../{KEY}/", f"/{KEY}/"):
        with pytest.raises(ValueError, match="has to name one file or one folder") as error:
            step(input=place)(draw)
        assert KEY not in "".join(traceback.format_exception(error.value)), "nobody replaces it in an import"


async def test_an_item_goes_on_only_with_a_pipeline_that_takes_its_input(world):
    """Items have the same name if their folders have, so they get numbers."""

    @step
    async def draw(ws, prompt="a fox"):
        raise RuntimeError(prompt)

    given = [Entry(folder=Path("repos/csvq")), Entry(folder=Path("repos/csvq")), Entry(file=Path("repos/CSVQ.pdf"))]
    Path("repos/CSVQ.pdf").touch()
    state = await run_pipeline(draw, given, world.out, world.settings)
    assert {id: item.reason.split(" (")[0] for id, item in state.items.items()} == dict.fromkeys(
        ("csvq", "csvq-2", "CSVQ-3"), "RuntimeError: a fox"
    )

    @step(input=f"{KEY}/")
    async def draw_folder(ws):
        pass

    hows = dict.fromkeys(open_record(world.out).ids(), How(draw_folder, world.settings))
    with pytest.raises(SettingsError, match=r"CSVQ-3: draw_folder needs a folder, for \[secret\]/"):
        await resume(world.out, hows, "CSVQ-3")
