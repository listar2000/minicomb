"""Values that a pipeline passes between steps: comparing them, and getting them back when a run resumes."""

import functools
import importlib
import json
import sys
from collections import Counter
from dataclasses import dataclass
from enum import Enum, StrEnum
from pathlib import Path, PurePosixPath
from typing import Any, NamedTuple

import pytest

from minicomb import LLM, Agent, Workspace
from minicomb.engine.codec import decode, encode, fingerprint


@dataclass(frozen=True)
class Sighting:
    bird: str
    where: Path
    photos: Workspace | None = None
    tags: Any = ()
    times_made: int = 0

    def __post_init__(self):
        object.__setattr__(self, "times_made", self.times_made + 1)

    @functools.cached_property
    def letters(self):
        return len(self.bird)


@dataclass
class Nest[T]:
    eggs: T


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


def twice(function):
    @functools.wraps(function)
    def wrapper(bird):
        return function(bird) * 2

    return wrapper


@twice
def by_weight(bird):
    return 9


endless = []
endless.append(endless)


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
        by_weight,
        Nest[int](3),
    ],
    ids=["json", "looks-like-ours", "paths-and-agents", "function", "marked", "wrapped", "generic"],
)
def test_a_value_comes_back_as_it_was(value):
    assert saved(value) == value


def test_objects_come_back_with_their_fields_and_without_init(tmp_path):
    photos = Workspace(tmp_path)
    sighting = Sighting("wren", Path("garden"), photos, tags=("small", {"brown": 1}))
    assert sighting.letters == 4, "what can be computed again is not in the way"

    again, check = saved([sighting, Shorter(limit=3)])

    assert again == sighting and again.photos is photos and again.times_made == 1
    assert isinstance(check, Shorter) and (check.name, check.limit) == ("shorter", 3)


class Colour(StrEnum):
    BROWN = "brown"


class Size(NamedTuple):
    cm: int


@dataclass
class Counted:
    bird: str

    def __post_init__(self):
        self.letters = len(self.bird)


@dataclass
class Mistaken(Exception):
    bird: str


@dataclass
class Tally(dict):
    bird: str


class Season(Sighting, Enum):
    SPRING = "swift", Path("roof")


@pytest.mark.parametrize(
    ("value", "found"),
    [
        ({"wren"}, "value, of type set"),
        ({"birds": [1, Sighting("wren", Path(), tags={"small"})]}, r"value\['birds'\]\[1\]\.tags, of type set"),
        ((Shorter(limit=object()),), r"value\[0\]\.limit, of type object"),
        ({"count": {3: "wrens"}}, r"value\['count'\].* key 3 "),
        (Counter("wren"), "Counter"),
        (Size(9), "Size"),
        (Colour.BROWN, "Colour"),
        (Season.SPRING, "Season has a `__new__` of its own"),
        (Mistaken("wren"), "Mistaken has a `__new__` of its own"),
        (Tally("wren"), "Tally has a `__new__` of its own"),
        (Counted("wren"), r"value\.letters is not a field of Counted"),
        (PurePosixPath("birds"), "PurePosixPath"),
        (Shorter, "type"),
        (Shorter(1).judge, "method"),
        (endless, "contains itself"),
        ([eval("lambda bird: bird")], r"value\[0\], because its source"),
    ],
)
def test_what_would_not_come_back_the_same_is_a_type_error_that_says_where_it_is(value, found):
    with pytest.raises(TypeError, match=found):
        encode(value, no_files)


RULES = """
from dataclasses import dataclass
from functools import wraps

class Rule:
    limit = 3

    async def judge(self, ws): ...

@dataclass
class Nest:
    eggs: int

def rank(bird, limit=1):
    return limit

shorter = lambda bird: len(bird)

def in_a_step():
    return lambda bird: bird.weight

def twice(function):
    return wraps(function)(lambda bird: 2 * function(bird))

@twice
def count(bird):
    return 9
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


@pytest.mark.parametrize(
    ("get", "old", "new"),
    [
        (lambda module: module.Rule(), "limit = 3", "limit = 4"),
        (lambda module: module.rank, "limit=1", "limit=2"),
        (lambda module: module.shorter, "len(bird)", "-len(bird)"),
        (lambda module: module.in_a_step(), "bird.weight", "-bird.weight"),
        (lambda module: module.count, "return 9", "return 8"),
    ],
    ids=["check", "function", "lambda", "lambda-in-a-step", "decorated"],
)
def test_code_in_a_value_changes_when_its_source_does(rules, get, old, new):
    running = rules(RULES)
    before = encode(get(running), no_files)
    assert encode(get(rules(RULES + "\nother = 1\n")), no_files) == before

    assert encode(get(rules(RULES.replace(old, new))), no_files) != before
    assert encode(get(running), no_files) == before, "an edit during a run does not reach the code that is running"


@pytest.mark.parametrize("name", ["Rule()", "Nest(3)", "rank"])
def test_code_that_is_gone_or_does_not_fit_any_more_is_a_lookup_error(rules, name):
    module = rules(RULES)
    encoded = encode(eval(name, vars(module)), no_files)
    name = name.split("(")[0]

    edits = ["", f"{name} = 'only a text now'"]
    if name != "rank":
        edits += [
            f"class {name}: ...",
            RULES.replace("limit = 3", "limit = 4").replace("eggs: int", "eggs: int\n    of: str"),
        ]
    for source in edits:
        rules(source)
        with pytest.raises(LookupError, match=name):
            decode(encoded, no_files)
    del sys.modules["bird_rules"]
    Path(module.__file__).unlink()
    importlib.invalidate_caches()
    with pytest.raises(LookupError, match="bird_rules"):
        decode(encoded, no_files)


def test_a_function_that_has_no_name_in_a_module_cannot_come_back():
    encoded = encode(lambda bird: bird, no_files)
    with pytest.raises(LookupError, match="<lambda>"):
        decode(encoded, no_files)


def test_a_record_cannot_make_an_object_of_any_class():
    with pytest.raises(LookupError, match="Marked"):
        decode({"$object": f"{__name__}:Marked", "shape": None, "attributes": {}}, no_files)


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
