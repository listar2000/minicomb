"""Deciders, which answer fixed questions about a text."""

from __future__ import annotations

import json
import time
from collections.abc import Mapping
from dataclasses import asdict, dataclass
from typing import Any

from minicomb.engine.context import decider_settings, emit, emit_usage, plugin, remember, secrets
from minicomb.errors import MinicombError
from minicomb.protocols import Answer, Choice, DecisionRequest, Message, Question, Score, YesNo
from minicomb.workspace import awaited

_SHOWN = 60
"""How many characters the page of an item shows of what a decider was asked about."""


@dataclass(frozen=True)
class Decider:
    """A decision model, which answers fixed questions about a text and writes nothing. The settings table
    `decider.<name>` says which model."""

    name: str

    @awaited
    async def ask(self, about: str | Mapping[str, Any], questions: Mapping[str, Question]) -> dict[str, Answer]:
        """Ask all questions about a text, or about JSON, in one request. The answers have the names of the questions.

        ```python
        found = await Decider("triage").ask(
            thread,
            {
                "scriptable": YesNo("Can a script solve it?"),
                "topic": Choice("What is it about?", {"network": "", "storage": "", "other": "anything else"}),
                "clarity": Score("How clear is the thread?", ["vague", "usable", "precise"]),
            },
        )
        if found["scriptable"].yes < 0.8 or found["topic"].choice == "other":
            raise Reject("not a fit")
        ```

        Each question is answered without the others. Raise `MinicombError` when an answer is missing, because the
        model may refuse a question, and that is no "no".
        """
        mine = decider_settings(self.name)
        if not questions:
            raise ValueError("a decider needs at least one question")
        text = about if isinstance(about, str) else json.dumps(about, ensure_ascii=False)
        asked = {name: asdict(question) for name, question in questions.items()}
        started = time.monotonic()
        # Not through `retrying`: this endpoint retries by itself.
        made = await plugin("provider", mine.provider).decide(
            DecisionRequest(mine.model, about, questions, options=mine.options)
        )
        answers = {name: made.answers[name] for name in questions if name in made.answers}
        told = ", ".join(f"{name} {_short(answers[name]) if name in answers else 'no answer'}" for name in questions)
        # The text loses its keys before it is cut, because a part of a key is not recognised later.
        shown = " ".join(secrets().clean(text)[: 2 * _SHOWN].split())
        shown = shown if len(shown) <= _SHOWN else f"{shown[: _SHOWN - 1]}…"
        problem = next((why for name in questions if (why := _problem(name, answers.get(name), questions[name]))), None)
        seconds, text = time.monotonic() - started, f"{shown}: {told}"
        emit("decided", agent=mine.name, model=mine.model, seconds=seconds, text=text, error=problem)
        emit_usage(mine, made.usage)
        found = {name: answer.value for name, answer in answers.items()}
        remember(
            Message("user", json.dumps({"about": about, "questions": asked}, ensure_ascii=False)),
            Message("assistant", json.dumps(found, ensure_ascii=False)),
        )
        if problem:
            raise MinicombError(f"decider.{self.name}: {problem}")
        return answers


def _short(answer: Answer) -> str:
    return answer.value if isinstance(answer.value, str) else f"{answer.value:.4g}"


def _problem(name: str, answer: Answer | None, question: Question) -> str | None:
    if answer is None:
        return f'the model did not answer the question "{name}"'
    return None if _fits(answer, question) else f'{answer.value!r} is no answer to the question "{name}"'


def _fits(answer: Answer, question: Question) -> bool:
    if isinstance(answer.value, bool):  # To Python, it is a number.
        return False
    match question, answer.kind, answer.value:
        case YesNo(), "yes", float() | int() as value:
            return 0 <= value <= 1
        case Choice(options=options), "choice", str(value):
            return value in options
        case Score(levels=levels), "score", float() | int() as value:
            return 0 <= value <= len(levels) - 1
    return False
