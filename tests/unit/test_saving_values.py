"""Values that a pipeline passes between steps: comparing them, and getting them back when a run resumes."""

import importlib
import json
import sys
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import Any

import pytest

from minicomb import LLM, Agent, Workspace
from minicomb._codec import decode, encode, fingerprint


@dataclass(frozen=True)
class Sighting:
    bird: str
    where: Path
    photos: Workspace | None = None
    tags: Any = ()
    times_made: int = 0

    def __post_init__(self):
        object.__setattr__(self, "times_made", self.times_made + 1)


class Shorter:
    """A check that is not one of minicomb's own."""

    __slots__ = ("limit", "name")

    def __init__(self, limit):
        self.name = "shorter"
        self.limit = limit

    async def judge(self, ws): ...


class Marked:
    """What a decorator such as `@check` puts in the place of a function."""

    def __init__(self, function):
        self.__wrapped__ = function


def by_size(bird):
    return len(bird)


@Marked
def by_name(bird):
    return bird


class Colour(StrEnum):
    BROWN = "brown"


def saved(value):
    """`value` after it was written to a file and read back, with the workspaces that were kept."""
    kept = {}

    def save(ws):
        kept[f"files-{len(kept)}"] = ws
        return f"files-{len(kept) - 1}"

    return decode(json.loads(json.dumps(encode(value, save))), kept.__getitem__)


def no_files(ws):
    raise AssertionError("there is no workspace in this value")


@pytest.mark.parametrize(
    "value",
    [
        {"count": 3, "size": 0.5, "seen": True, "note": None, "names": ["wren", ("robin", ["tit"])]},
        {"$function": "os:getcwd", "in": [{"$tuple": [1]}, {"$mapping": {}}]},
        {"first": Path("birds/wren.md"), "judge": LLM("editor"), "writers": (Agent("a"), Agent("b"))},
        by_size,
        by_name.__wrapped__,
    ],
    ids=["json", "looks-like-ours", "paths-and-agents", "function", "decorated-function"],
)
def test_a_value_comes_back_as_it_was(value):
    assert saved(value) == value


def test_objects_come_back_with_their_fields_and_without_init(tmp_path):
    photos = Workspace(tmp_path)
    sighting = Sighting("wren", Path("garden"), photos, tags=("small", {"brown": 1}))

    again, check = saved([sighting, Shorter(limit=3)])

    assert again == sighting and again.photos is photos and again.times_made == 1
    assert isinstance(check, Shorter) and (check.name, check.limit) == ("shorter", 3)


@pytest.mark.parametrize(
    ("value", "name"),
    [
        ({"wren"}, "set"),
        ({"birds": [Sighting("wren", Path(), tags={"small"})]}, "set"),
        ({3: "wrens"}, "int"),
        (Colour.BROWN, "Colour"),
        (Shorter, "type"),
        (Shorter(1).judge, "method"),
        (Shorter(limit=object()), "object"),
    ],
)
def test_a_value_that_cannot_be_saved_is_a_type_error_that_names_its_type(value, name):
    with pytest.raises(TypeError, match=rf"of type {name}\b"):
        encode(value, no_files)


RULES = """
class Rule:
    limit = 3

    async def judge(self, ws): ...

def rank(bird):
    return 1
"""


@pytest.fixture
def rules(tmp_path, monkeypatch):
    """A function that gives a pipeline's module some source, as if minicomb had started again after an edit."""
    monkeypatch.syspath_prepend(tmp_path)

    def load(source):
        (tmp_path / "bird_rules.py").write_text(source)
        sys.modules.pop("bird_rules", None)
        importlib.invalidate_caches()
        return importlib.import_module("bird_rules")

    monkeypatch.setattr(sys, "dont_write_bytecode", True)
    yield load
    sys.modules.pop("bird_rules", None)


def test_a_check_from_outside_changes_when_the_source_of_its_class_does(rules, tmp_path):
    rule = rules(RULES).Rule()
    before = encode(rule, no_files)
    assert encode(rules(RULES + "\nother = 1\n").Rule(), no_files) == before

    edited = RULES.replace("limit = 3", "limit = 4")
    assert encode(rules(edited).Rule(), no_files) != before
    assert encode(rule, no_files) == before, "an edit during a run does not reach the class that is running"


@pytest.mark.parametrize("name", ["Rule", "rank"])
def test_code_that_is_gone_is_a_lookup_error(rules, name):
    module = rules(RULES)
    encoded = encode(module.Rule() if name == "Rule" else module.rank, no_files)

    for source in ["", f"{name} = 'only a text now'"]:
        rules(source)
        with pytest.raises(LookupError, match=name):
            decode(encoded, no_files)
    del sys.modules["bird_rules"]
    Path(module.__file__).unlink()
    importlib.invalidate_caches()
    with pytest.raises(LookupError, match="bird_rules"):
        decode(encoded, no_files)


def test_a_fingerprint_shows_every_change_that_matters(tmp_path):
    ws = Workspace(tmp_path)
    ws.write("count.sh", "ls | wc -l")
    ws.write("birds/wren.md", "Wren.")
    (tmp_path / "best.md").symlink_to("birds/wren.md")
    (tmp_path / "gone.md").symlink_to("nowhere")
    before = fingerprint(ws)
    assert fingerprint(ws.fork()) == before

    def replace_link(name, target):
        (tmp_path / name).unlink()
        (tmp_path / name).symlink_to(target)

    for name, change in {
        "count.sh": lambda: (tmp_path / "count.sh").chmod(0o755),
        "birds/wren.md": lambda: ws.write("birds/wren.md", "Robin."),
        "gone.md": lambda: replace_link("gone.md", "somewhere"),
        "best.md": lambda: ws.copy("birds/wren.md", "best.md"),
        "new.md": lambda: ws.write("new.md", ""),
    }.items():
        change()
        after = fingerprint(ws)
        assert {name for name in before | after if before.get(name) != after.get(name)} == {name}
        before = after
