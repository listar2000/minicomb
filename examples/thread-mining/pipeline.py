"""Find the forum threads that are worth a task, and rebuild the problem of each on a machine."""

from pathlib import Path

from checks import SCRIPTS, breaks_and_can_be_repaired, is_the_problem_of_the_thread

from minicomb import LLM, Agent, Decider, Reject, YesNo, step
from minicomb.components import prompts

HERE = Path(__file__).parent

QUESTIONS = {
    "is_broken": YesNo(
        "Does something go wrong on a system that worked or should work, and does a repair put it right?",
        yes="a command, a job or a service fails, or does something else than it should",
        no="someone asks how to do something, how something works, which of two things is better, or for an opinion",
    ),
    "fits_a_container": YesNo(
        "Can the same problem be shown and repaired in one Linux container, as root?",
        yes="it is about files, commands, settings or services of a single Linux system",
        no="it needs real hardware, a certain kernel, a second machine, an account at a company, Windows or a desktop",
    ),
    "has_a_repair": YesNo(
        "Does the accepted answer say exactly what the cause was, and what to change?",
        no="it only guesses, gives general advice, or says that it cannot be done",
    ),
}
UNLIKELY, LIKELY = 0.3, 0.7
"""Up to the first, a yes counts as a no. From the second on, it counts as a yes. An LLM decides what lies between."""

VERDICT = {
    "type": "object",
    "required": ["why", "worth_it"],
    "additionalProperties": False,
    "properties": {"why": {"type": "string"}, "worth_it": {"type": "boolean"}},
}

triage = Decider("triage")
second_reader = LLM("second_reader")
builder = Agent("builder")

prompt_from = prompts(HERE / "prompts")


@step(writes=["thread.md", *SCRIPTS])
async def mine_thread(ws, prompt: str) -> None:
    """The prompt is a thread: a question about a server, and its answers."""
    await select(ws, prompt)
    await ws.write("thread.md", prompt)
    await builder.work(
        ws,
        prompt_from("rebuild"),
        writes=SCRIPTS,
        until=[breaks_and_can_be_repaired, is_the_problem_of_the_thread],  # The latter asks the judge in `checks.py`.
    )


@step(writes=())
async def select(ws, thread: str) -> None:
    """Reject a thread that is not worth a task. A decider reads each one, and an LLM those that it is not sure of."""
    answers = await triage.ask(thread, QUESTIONS)
    weakest = min(answers, key=lambda name: answers[name].yes)  # `.yes` is the probability of a yes.
    likelihood = answers[weakest].yes
    if likelihood <= UNLIKELY:
        raise Reject(f"the decider says no to {weakest}")
    if likelihood < LIKELY:
        criteria = "\n".join(f"- {each.question} It is no if {each.no}." for each in QUESTIONS.values())
        verdict = await second_reader.ask(prompt_from("second-look", criteria=criteria, thread=thread), schema=VERDICT)
        if not verdict["worth_it"]:
            raise Reject(verdict["why"])
