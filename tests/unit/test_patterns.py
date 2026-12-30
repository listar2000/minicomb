"""What patterns mean, by the rules P1 to P6 of docs/dev/history.md."""

import itertools
import random

import pytest

from minicomb import patterns
from tests.support import model
from tests.support.model import Patterns

PARTS = ["a", "b", "ab", "a.md", "*", "**", "a*", "*b", "a**b", "*.md", "[a]", "a+"]
NAMES = [
    "/".join(p) for n in (1, 2, 3) for p in itertools.product(["a", "b", "ab", "a.md", "axb", "[a]", "x"], repeat=n)
]


def some_patterns(chance: random.Random) -> Patterns:
    if chance.random() < 0.05:
        return None
    signs = ["", "", "", "!"] if chance.random() < 0.8 else ["!"]
    return patterns.checked(
        [
            chance.choice(signs)
            + "/".join(chance.choices(PARTS, k=chance.choice([1, 1, 2, 2, 3])))
            + chance.choice(["", "/"])
            for _ in range(chance.choice([0, 1, 1, 2, 3]))
        ]
    )


def test_patterns_mean_what_the_rules_say():
    """P1 to P4 and P6, for random patterns and all short names: `patterns.py` and the model agree."""
    chance = random.Random(1)
    for _ in range(300):
        one, other = some_patterns(chance), some_patterns(chance)
        ours, theirs = ({name for name in NAMES if model.covers(each, name)} for each in (one, other))
        assert {name for name in NAMES if patterns.covers(one, name)} == ours, one
        assert patterns.overlap(one, other) == patterns.overlap(other, one), (one, other)
        assert patterns.overlap(one, other) or not ours & theirs, f"P6: {one} and {other} both cover {ours & theirs}"
        for folder in ("a", "a/b", "x"):
            into = {name for name in ours if name == folder or name.startswith(f"{folder}/")}
            assert patterns.leads_to(one, folder) or not into, f"{one} covers {into}"
        outside = patterns.below("x/a", one)
        assert {name for name in NAMES if patterns.covers(outside, f"x/a/{name}")} == ours, one
        assert not any(patterns.covers(outside, name) for name in ("y", "x/b", "x/ab", "y/x/a/b")), one
        if patterns.within(one, other) is None:
            # Who names a file that a pattern covers does not mean a folder of that name.
            plain = {name for name in patterns.names_in(one) if model.covers(other, name)}
            beyond = {name for name in ours - theirs if not plain & {*model.around(name)}}
            assert not beyond, f"{one} is not within {other}, because of {beyond}"


@pytest.mark.parametrize(
    ("rule", "given", "covered", "not_covered"),
    [
        ("P1", "a", ["a", "a/b", "a/b/c"], ["ab", "b/a"]),
        ("P1", "a/", ["a", "a/b"], ["ab"]),
        ("P2", "*.md", ["x.md", ".md"], ["d/x.md", "x.md/y", "x.mdx"]),
        ("P2", "d/*", ["d/x"], ["d", "d/x/y"]),
        ("P2", "**/a.md", ["a.md", "d/a.md", "d/e/a.md"], ["ba.md", "a.md/x"]),
        ("P2", "d/**", ["d/x", "d/x/y"], ["d", "e/d/x"]),
        ("P2", "t*/", ["t", "task", "task/x/y"], ["a/task"]),
        ("P3", ["!d/x", "d/"], ["d/z"], ["d/x", "d/x/y", "e"]),
        ("P3", ["!d/"], ["a", "e/d"], ["d", "d/x"]),
        ("P4", None, ["a", "a/b"], []),
        ("P4", [], [], ["a", "a/b"]),
    ],
    ids=str,
)
def test_what_a_pattern_covers(rule, given, covered, not_covered):
    kept = patterns.checked(given)
    for covers in (patterns.covers, model.covers):
        assert [name for name in [*covered, *not_covered] if covers(kept, name)] == covered


@pytest.mark.parametrize("pattern", ["../a", "a/../../b", "/a", "!/a", "!../a", ""])
def test_a_pattern_never_leads_out(pattern):
    """P5."""
    with pytest.raises(ValueError):
        patterns.checked(pattern)
