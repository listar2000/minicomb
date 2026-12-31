"""The API reference: every public call, with the text of its docstring. That is its only source, also for an editor."""

from __future__ import annotations

import ast
import dataclasses
import inspect
import json
import re
import textwrap
from collections.abc import Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from functools import cache
from importlib import import_module
from typing import Any, TypeAliasType, get_overloads

from rich.text import Text

from minicomb import Check, Service
from minicomb.cli.text import ENDLESS, READABLE, REPOSITORY, in_columns, paragraphs, whole
from minicomb.errors import SettingsError, closest

SECTIONS: Mapping[str, Sequence[str]] = {
    "Writing a pipeline": ["minicomb"],
    "Harbor tasks": ["minicomb.harbor"],
    "Components": ["minicomb.components", "minicomb.components.harbor"],
    "Writing a plug-in": ["minicomb.protocols", "minicomb.errors:SandboxEnded,SaveGone", "minicomb.shell:ShellSandbox"],
}
"""Where the public names are: all that a module lists in `__all__`, or the ones named here."""

_FIRST = (
    "Workspace",
    "step",
    "Agent",
    "LLM",
    "Decider",
    "check",
    "verify",
    "Rubric",
    "Sandbox",
    "SandboxProvider",
    "solve",
)
"""What a reader needs first. The rest of a section follows by name."""
_MADE_BY_MINICOMB = {
    "Workspace",
    "Version",
    "Session",
    "Work",
    "Step",
    "Check",
    "Report",
    "Job",
    "Trial",
    "Trials",
    "Round",
    "Answer",
}
"""What a pipeline only gets, so nobody has to know how to make one."""
_CALLED_BY_MINICOMB = {"Check.judge", "Rubric.judge", "Service.in_run"}
"""Methods that are no use to anyone else. A `judge` that a pipeline called would also see files that it must not."""


@dataclass(frozen=True)
class Entry:
    """A public name, or a part of one."""

    name: str
    """As a pipeline writes it: `ws.copy`, `Agent`, `solve`."""
    text: str
    call: str = ""
    """How to call it, on several lines if it is long. Empty for a value."""
    short: str = ""
    """The same with only what it needs. Empty for a value that nobody computes."""
    kind: str = ""
    """The type of a value, and for a class, the one that it adds to."""
    module: str = ""
    """Where to import it from. Empty for a part."""
    parts: tuple[Entry, ...] = ()
    owner: str = ""
    """The class of a part."""

    @property
    def summary(self) -> str:
        """Its first sentence."""
        return re.split(r"(?<=\.)\s", " ".join(self.text.split()), maxsplit=1)[0]

    @property
    def names(self) -> list[str]:
        """What it can be called, from its full name to only the last part."""
        last = self.name.rpartition(".")[2]
        return [self.name, *([f"{self.owner}.{last}"] if self.owner else []), last]


LINK = re.compile(r"\bdocs/([\w/.-]+\.md(?:#[\w-]+)?)\b")
"""How a docstring names a guide, or a heading of one."""


@dataclass(frozen=True)
class Code:
    """An example in a docstring."""

    text: str
    language: str = "python"


def blocks(text: str) -> Iterator[Code | list[str]]:
    """The parts of a docstring: code, and a paragraph or a list as its items, each in one line."""
    parts = iter(re.split(r"^```(\w*)\n(.*?)^```$", text, flags=re.MULTILINE | re.DOTALL))
    for part in parts:
        if part.strip():
            for block in re.split(r"\n\s*\n", part.strip("\n")):
                if block.startswith("    "):
                    yield Code(textwrap.dedent(block))
                else:
                    yield [" ".join(each.split()) for each in re.split(r"\n(?=- )", block)]
        if (language := next(parts, None)) is not None:
            yield Code(next(parts), language)


@cache
def reference() -> dict[str, list[Entry]]:
    """All public names by section."""
    found = {}
    for section, places in SECTIONS.items():
        entries = []
        for place in places:
            name, _, chosen = place.partition(":")
            module = import_module(name)
            values = _values_in(ast.parse(inspect.getsource(module)).body)
            entries += [_entry(module, each, values) for each in (chosen.split(",") if chosen else module.__all__)]
        first = {name: n for n, name in enumerate(_FIRST)}
        found[section] = sorted(entries, key=lambda entry: (first.get(entry.name, len(first)), entry.name.lower()))
    return found


def _entry(module: Any, name: str, values: Mapping[str, tuple[str, str]]) -> Entry:
    thing = getattr(module, name)
    if inspect.isclass(thing):
        entry = _class(name, thing)
    elif isinstance(thing, Service):
        files, run = _parameters(type(thing).__call__, 1)[0], type(thing).run
        text = f"{values[name][1]}\n\n{inspect.getdoc(run)}"
        entry = Entry(name, text, **_calls(name, "await ", [files, *_parameters(run, 2)], run))
    elif isinstance(thing, Check):
        entry = Entry(name, inspect.getdoc(inspect.unwrap(thing)) or "", kind="Check")
    elif callable(thing):
        entry = _function(name, thing)
    else:
        kind, text = values[name]
        entry = Entry(name, text, kind=kind or repr(thing))
    return dataclasses.replace(entry, module=module.__name__)


def _class(name: str, cls: type) -> Entry:
    written = inspect.isabstract(cls) or getattr(cls, "_is_protocol", False)
    of_one_word = name.istitle() or name.isupper()
    on = "ws" if name == "Workspace" else name.lower() if of_one_word and not written else name
    parts: dict[str, Entry] = {}
    ours = [base for base in reversed(cls.__mro__) if base.__module__.startswith("minicomb.")]
    text = ""
    for base in ours:
        tree = ast.parse(textwrap.dedent(inspect.getsource(base))).body[0]
        assert isinstance(tree, ast.ClassDef)
        text = ast.get_docstring(tree) or ""  # A dataclass without one gets its signature as `__doc__`.
        inits = [node for node in tree.body if isinstance(node, ast.FunctionDef) and node.name == "__init__"]
        for value, (kind, told) in _values_in([*tree.body, *(line for init in inits for line in init.body)]).items():
            parts[value] = Entry(f"{on}.{value}", told, kind=kind, owner=name)
        for each, thing in vars(base).items():
            if each.startswith("_") or f"{name}.{each}" in _CALLED_BY_MINICOMB:
                continue
            if isinstance(thing, property):
                kind = str(thing.fget.__annotations__["return"])
                parts[each] = Entry(
                    f"{on}.{each}", inspect.getdoc(thing) or "", short=f"{on}.{each}", kind=kind, owner=name
                )
            elif inspect.isfunction(thing):
                part = _function(f"{on}.{each}", thing, leave_out=1)
                call = _definition(each, thing) if written else part.call
                parts[each] = dataclasses.replace(part, call=call, owner=name)

    call = {}
    if not (written or name in _MADE_BY_MINICOMB):
        begin = next((base.__dict__["__init__"] for base in reversed(ours) if "__init__" in base.__dict__), None)
        call = _calls(name, "", _parameters(begin, 1, cls) if begin else ["text: str", "/"], None)
        if begin and begin.__doc__ and not begin.__doc__.startswith("Initialize self"):
            text += f"\n\n{inspect.getdoc(begin)}"
    if "__call__" in vars(cls):
        call = {"call": _calls(name.lower(), "await ", _parameters(vars(cls)["__call__"], 1), None)["call"]}
        text += f"\n\n{inspect.getdoc(vars(cls)['__call__'])}"
    kinds = [base.__name__ for base in ours[-2:-1]]
    return Entry(name, text, kind=kinds[0] if kinds else "", parts=tuple(parts.values()), **call)


def _function(name: str, function: Any, *, leave_out: int = 0) -> Entry:
    text = inspect.getdoc(function) or ""
    if ways := get_overloads(function):  # It is a decorator.
        lines = [
            f"@{name}{_in_brackets(_parameters(way, 0))}" if inspect.getfullargspec(way).kwonlyargs else f"@{name}"
            for way in ways
        ]
        return Entry(name, text, "\n".join(lines), f"@{name}")
    inner = inspect.unwrap(function)
    before = (
        "await " if inspect.iscoroutinefunction(inner) else "async with " if inspect.isasyncgenfunction(inner) else ""
    )
    return Entry(name, text, **_calls(name, before, _parameters(inner, leave_out), inner))


def _definition(name: str, function: Any) -> str:
    """How a class of one's own defines a method."""
    begin = "async def" if inspect.iscoroutinefunction(function) else "def"
    return f"{begin} {name}{_in_brackets(_parameters(function, 0))} -> {function.__annotations__['return']}: ..."


def _calls(name: str, before: str, parameters: Sequence[str], function: Any) -> dict[str, Any]:
    """How to call it, whole and in short."""
    result = function and function.__annotations__.get("return")
    if before == "async with ":
        result = re.sub(r"^AsyncIterator\[(.+)\]$", r"\1", result)
    by_name = parameters.index("*") if "*" in parameters else len(parameters)
    needed = [
        each.partition(":")[0] + ("=..." if n > by_name else "")
        for n, each in enumerate(parameters)
        if "=" not in each and each not in ("*", "/")
    ]
    # Python takes nothing without a name after an argument with one.
    optional = any("=" in each for each in parameters) and not any("=" in each for each in needed)
    return {
        "call": f"{before}{name}{_in_brackets(parameters)}{f' -> {result}' if result else ''}",
        "short": f"{name}({', '.join([*needed, *(['...'] if optional else [])])})",
    }


def _in_brackets(parameters: Sequence[str]) -> str:
    line = f"({', '.join(parameters)})"
    return line if len(line) <= READABLE * 0.6 else "".join(["(\n", *(f"    {each},\n" for each in parameters), ")"])


def _parameters(function: Any, leave_out: int, cls: type | None = None) -> list[str]:
    """The arguments as one would write them, without the first ones, such as `self`."""
    made = {
        field.name: field.default_factory()
        for field in (dataclasses.fields(cls) if cls and dataclasses.is_dataclass(cls) else ())
        if field.default_factory is not dataclasses.MISSING
    }
    told, by_name = [], False
    for each in [*inspect.signature(function).parameters.values()][leave_out:]:
        if each.kind is each.KEYWORD_ONLY and not by_name:
            told.append("*")
            by_name = True
        star = {each.VAR_POSITIONAL: "*", each.VAR_KEYWORD: "**"}.get(each.kind, "")
        by_name = by_name or star == "*"
        kind = "" if each.annotation is each.empty else f": {_written_out(each.annotation, function)}"
        default = made.get(each.name, each.default)
        value = json.dumps(default) if isinstance(default, str) else repr(default)
        value = f"{type(default).__name__}()" if dataclasses.is_dataclass(default) else value
        # A long default has a name of its own.
        public = {id(function.__globals__[name]): name for name in function.__globals__.get("__all__", ())}
        value = public.get(id(default), value) if not isinstance(default, bool | int | None) else value
        told.append(f"{star}{each.name}{kind}" + ("" if default is each.empty else f" = {value}"))
    return told


def _written_out(kind: str, function: Any) -> str:
    """A type without the names that only minicomb's own code has for one, such as `Reading`."""
    for name in re.findall(r"\w+", kind):
        if isinstance(alias := function.__globals__.get(name), TypeAliasType):
            told = re.sub(r"\b(?:\w+\.)+(\w)", r"\1", str(alias.__value__)).replace("Checker", "Check | Rubric")
            kind = re.sub(rf"\b{name}\b", told, kind)
    return re.sub(r"\bP\.(kw)?args\b", "Any", kind)


def _values_in(body: Iterable[ast.stmt]) -> dict[str, tuple[str, str]]:
    """The type and the text of each public value: one with a type, or with a text below it."""
    found = {}
    lines = [*body]
    for line, below in zip(lines, [*lines[1:], None], strict=True):
        target = (
            line.target
            if isinstance(line, ast.AnnAssign)
            else line.targets[0]
            if isinstance(line, ast.Assign)
            else None
        )
        name = getattr(target, "id", None) or getattr(target, "attr", None) or "_"
        text = (
            ast.literal_eval(below.value)
            if isinstance(below, ast.Expr) and isinstance(below.value, ast.Constant)
            else ""
        )
        kind = ast.unparse(line.annotation) if isinstance(line, ast.AnnAssign) else ""
        if not name.startswith("_") and (kind or text):
            found[name] = re.sub(r"^ClassVar\[(.+)\]$", r"\1", kind), inspect.cleandoc(text)
    return found


# Finding one


def look_up(asked: str) -> list[Entry]:
    """The entries that `asked` can mean: a full name, only its last part, as in `copy`, or all names of a module."""
    asked = re.sub(r"^(await |async with |@)*|\(.*$", "", asked.strip())
    entries = [entry for section in reference().values() for entry in section]
    full = asked if f"{asked}.".startswith("minicomb.") else f"minicomb.{asked}"
    modules = {entry.module for entry in entries if f"{full}.".startswith(f"{entry.module}.")}
    name, module = asked, max(modules, key=len, default="")
    if full in modules:
        return [entry for entry in entries if f"{entry.module}.".startswith(f"{full}.")]
    if module == "minicomb" and full != asked:  # `solve` can be in any module.
        module = ""
    elsewhere = {f"minicomb.{each}": f"{entry.module}.{each}" for entry in entries for each in entry.names}
    if chosen := [entry for entry in entries if entry.module == module]:
        entries, asked = chosen, full.removeprefix(f"{module}.")
    everything = [each for entry in entries for each in (entry, *entry.parts)]

    for same in (str, str.lower):
        # A call before a value, because `run` is more often one than the script of a harness.
        for wanted in (lambda entry: entry.names[:-1], lambda entry: entry.names):
            if found := [each for each in everything if same(asked) in map(same, wanted(each))]:
                return found
    known = dict.fromkeys(name for entry in everything for name in entry.names)
    meant = elsewhere.get(name) or closest(asked, known)
    raise SettingsError(
        f"minicomb has no public name {name}; " + (f'did you mean "{meant}"?' if meant else "`minicomb api` lists them")
    )


# Drawing


def describe_index(width: int) -> list[Text]:
    """Every call, below what it belongs to."""
    lines = []
    for section, entries in reference().items():
        rows = []
        for entry in entries:
            rows.append((Text(entry.short or entry.name, "bold"), entry.summary))
            rows += [(Text(f"  {part.short}"), part.summary) for part in entry.parts if part.short]
        lines += [Text(section, "bold cyan"), *in_columns(*rows, width=_page(width)), Text()]
    return lines[:-1]


def describe_found(entries: Sequence[Entry], width: int) -> list[Text]:
    """The page of an entry, or a list if there are several."""
    if len(entries) > 1:
        rows = [(Text(each.short or each.name, "bold"), each.summary) for each in entries]
        return in_columns(*rows, width=_page(width))
    [entry] = entries
    on = entry.name.partition(".")[0]
    lines = [Text(f"from {entry.module} import {entry.name}" if entry.module else f"{on}: {entry.owner}", "dim")]
    is_value = entry.kind and not (entry.call or entry.parts)
    title = entry.call or (f"{entry.name}: {entry.kind}" if is_value else entry.name)
    if title != entry.name or not entry.module:
        lines += [Text(line, "bold") for line in title.splitlines()]
    if entry.text:
        lines += [Text(), *_told(entry.text, width)]
    if entry.kind and not is_value:
        lines += [Text(), Text(f"A kind of {entry.kind}.")]
    values = [(whole(f"{part.name}: {part.kind}"), _begin(part.text)) for part in entry.parts if not part.short]
    calls = [(whole(part.short), part.summary) for part in entry.parts if part.short]
    for rows in filter(None, (values, calls)):
        lines += [Text(), *in_columns(*rows, width=_page(width))]
    return lines


def _page(width: int) -> int:
    return width if width == ENDLESS else min(width, READABLE)


def _begin(text: str) -> str:
    """The first paragraph, which is all there is of most values."""
    first, *more = text.split("\n\n")
    return " ".join(first.split()) + (" …" if more else "")


def _told(text: str, width: int) -> list[Text]:
    """A docstring on the screen, with links that work from anywhere."""
    text = LINK.sub(lambda page: f"{REPOSITORY}/{page[0]}", text)
    lines: list[str] = []
    for block in blocks(text):
        if isinstance(block, Code):
            lines += [f"  {line}" for line in block.text.splitlines()]
        for each in () if isinstance(block, Code) else block:
            first, *more = paragraphs(each, width)
            lines += [first, *(f"  {line}" if each.startswith("- ") else line for line in more)]
        lines.append("")
    return [Text(line) for line in lines[:-1]]
