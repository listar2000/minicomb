"""Values that a pipeline passes between steps: comparing them, and getting them back when a run resumes."""

import functools
import importlib
import json
import sys
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import Any, NamedTuple

import pytest

from minicomb import LLM, Agent, step
from minicomb.engine.codec import decode, encode
from tests.support.world import KEY


@dataclass(frozen=True)
class Sighting:
    bird: str
    tags: Any = ()


class Marked:
    """What a decorator such as `@check` puts in the place of a function."""

    def __init__(self, function):
        self.__wrapped__ = function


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


def no_files(version):
    raise AssertionError("there is no version in this value")


@pytest.mark.parametrize(
    "value",
    [
        {"$function": "os:getcwd", "in": [{"$tuple": [1]}, {"$mapping": {}}], "names": ("robin", ["tit"])},
        {"first": Path("birds/wren.md"), "judge": LLM("editor"), "writers": (Agent("a"), Agent("b"))},
        by_name.__wrapped__,
        by_weight,
    ],
    ids=["looks-like-ours", "paths-and-agents", "marked", "wrapped"],
)
def test_a_value_comes_back_as_it_was(value):
    assert decode(json.loads(json.dumps(encode(value, no_files))), no_files) == value


class Colour(StrEnum):
    BROWN = "brown"


class Size(NamedTuple):
    cm: int


@dataclass
class Counted:
    bird: str

    def __post_init__(self):
        self.letters = len(self.bird)


@pytest.mark.parametrize(
    ("value", "found"),
    [
        ({"birds": [1, Sighting("wren", tags={"small"})]}, r"value\['birds'\]\[1\]\.tags, of type set"),
        ({"count": {3: "wrens"}}, r"value\['count'\].* key 3 "),
        (Size(9), "Size"),
        (Colour.BROWN, "Colour"),
        (Counted("wren"), r"value\.letters is not a field of Counted"),
        (endless, "contains itself"),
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

def rank(bird):
    return 1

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
        (lambda module: module.rank, "return 1", "return 2"),
        (lambda module: module.in_a_step(), "bird.weight", "-bird.weight"),
        (lambda module: module.count, "return 9", "return 8"),
    ],
    ids=["check", "function", "lambda", "decorated"],
)
def test_code_in_a_value_changes_when_its_source_does(rules, get, old, new):
    running = rules(RULES)
    before = encode(get(running), no_files)
    assert encode(get(rules(RULES + "\nother = 1\n")), no_files) == before

    assert encode(get(rules(RULES.replace(old, new))), no_files) != before
    assert encode(get(running), no_files) == before, "an edit during a run does not reach the code that is running"


@pytest.mark.parametrize(
    ("name", "edited"),
    [
        ("rank", ""),
        ("rank", "rank = 'only a text now'"),
        ("Nest", RULES.replace("eggs: int", "eggs: int\n    of: str")),
        ("Rule", RULES.replace("limit = 3", "limit = 4")),
    ],
    ids=["gone", "something else", "another field", "another rule"],
)
def test_code_that_is_gone_or_does_not_fit_any_more_is_a_lookup_error(rules, name, edited):
    module = rules(RULES)
    encoded = encode({"rank": module.rank, "Nest": module.Nest(3), "Rule": module.Rule()}[name], no_files)

    rules(edited)

    with pytest.raises(LookupError, match=name):
        decode(encoded, no_files)


async def test_a_path_to_nothing_neither_repeats_the_call_nor_keeps_a_key_in_its_result(world):
    (world.folder / "disk").mkdir()
    world.out.symlink_to(world.folder / "disk")  # So one path can be spelled in two ways.
    planned, made, got = world.out / "items/item/page.md", [], []

    @step
    async def plan(ws):
        made.append(1)
        return [f"by {KEY}", planned, planned.resolve()]

    @step
    async def pipeline(ws):
        got.append(await plan(ws))
        assert len(got) == 2, "the first run stops here"

    await world.run_one(pipeline)
    await world.run_one(pipeline)
    assert (got, len(made)) == ([["by [secret]", planned, planned.resolve()]] * 2, 1)


async def test_a_step_can_tell_two_spellings_of_a_path_in_the_record(world, monkeypatch):
    folder, seen = world.out / "items/item", []
    names = [folder / "calls/page.md", folder / "history/../calls/page.md", Path("calls/page.md")]

    @step
    async def look(ws, name):
        seen.append(name)

    @step
    async def pipeline(ws):
        await look(ws, names[len(seen)])
        raise AssertionError("each run stops here")

    for _ in names:
        await world.run_one(pipeline)
        monkeypatch.chdir(folder)
    assert seen == names
