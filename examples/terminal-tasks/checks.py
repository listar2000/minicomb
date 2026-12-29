"""What code and the judge look at, in the order of the pipeline."""

import ast

from minicomb import LLM, Report, Rubric, Workspace, check

judge = LLM("judge")


def remarks(report: Report) -> str:
    """What the judge found wanting although the rubric passed. It ends the next message to the author."""
    found = [
        f"- {criterion}, {result.scores[criterion]} of {result.out_of}: {why}"
        for result in report.results
        for criterion, why in (result.reasons or {}).items()
        if result.scores[criterion] < result.out_of
    ]
    return "\n".join(["\n## What a judge found in the last step", "", *found, ""]) if found else ""


# Annotation


def unfit(labels: dict) -> list[str]:
    """Which of the strict criteria a thread misses."""
    wanted = ("scriptable", "terminal_compatible", "verifiable", "linux_in_docker")
    missing = [f"it is not {name}" for name in wanted if not labels[name]]
    missing += [f"it needs {need}" for need in labels["needs"]]
    if labels["complexity"] != "moderate":
        missing.append(f"it is {labels['complexity']}, not moderate")
    return missing


# Specification

in_the_top_two_tiers = Rubric(
    judge,
    {
        "testable": "A program can decide each point under `Done when` in spec.md by using the system, and always "
        "decides the same.",
        "complete": "Someone who has only spec.md can build the machine, the solution and the tests without inventing "
        "anything that matters. Environment, tools, input and output formats and success are concrete.",
        "clear": "The part `For the solver` has one meaning, agrees with the rest of spec.md, and does not say what "
        "the part `For the builder` says.",
    },
    name="tier",
    instruction="The points are tiers.\n"
    "3: ready to build. For example, each point under `Done when` names what one runs and what comes back, and the odd "
    "cases are settled too.\n"
    "2: good, with gaps that the builder can close alone once you name them, and the task stays the same. For example, "
    "nothing says if a shop without sales gets a row in the report, or a test hopes that two programs meet at the "
    "right moment and could force it. The builder gets what you write.\n"
    "1: it has to be written again. One contradiction about the machine or about what is asked is enough. For example, "
    "the request says that a run by hand works, but with the files as given it cannot, or nobody can see from outside "
    "whether the goal is reached. A specification with a 1 is thrown away.\n"
    "0: one cannot tell what the task is.",
    points=3,
    minimum_each=2,
    reading=["spec.md", "seed.md"],
)


@check
def is_rewritten(ws: Workspace, before: str):
    if ws.read("spec.md") == before:
        yield "spec.md is as it was, but it has to become harder"


# Task


@check
def is_plain_text(ws: Workspace):
    """The judge has to be able to read the whole task. Reading a file that is not text is a problem."""
    sizes = {name: len(ws.read(name).encode()) for name in ws.files()}
    if sum(sizes.values()) > 150_000:
        largest = max(sizes, key=sizes.get)
        yield (
            f"task/ has {sum(sizes.values()) // 1000} KB of files, and at most 150 KB are allowed. The largest is "
            f"task/{largest}. Make data with a script, while the image is built or when the tests start"
        )


@check
def has_five_to_ten_tests(ws: Workspace):
    try:
        parts = ast.parse(ws.read("tests/test_outputs.py")).body
    except SyntaxError as error:
        yield f"tests/test_outputs.py is not valid Python: {error}"
        return
    count = sum(isinstance(part, ast.FunctionDef) and part.name.startswith("test_") for part in parts)
    if not 5 <= count <= 10:
        yield f"tests/test_outputs.py has {count} test functions at its top level; it needs 5 to 10"


is_a_good_task = Rubric(
    judge,
    {
        "coherent": "task/instruction.md asks for what the part `For the solver` of spec.md describes, or for more of "
        "the same kind. The tests check what the instruction asks and what the machine shows, no more and no "
        "less. Names, paths, formats and values agree in all files of task/.",
        "tested": "Each test observes what the system does, not the text of a file and not only that something "
        "exists. Each demand of the instruction has a test, also one such as to leave a service running. None depends "
        "on chance or on today's date, and only a test of what has to run in the end depends on a process that the "
        "solver left. Every right solution passes, also one unlike task/solution/solve.sh, and a careless one fails.",
        "clean": "Neither task/instruction.md nor anything that a solver finds on the finished machine gives away a "
        "cause, a command that solves the task or a value to set, is labelled as a fault or looks planted. A script "
        "that the Dockerfile deletes after it made something is not on the machine.",
        "long": "Solving the task takes at least five distinct steps that are not trivial, counted from finding the "
        "causes to checking the repair, and no single edit or command passes the tests.",
    },
    name="good_task",
    points=4,
    minimum_each=3,
    reading=["spec.md", "task/"],
)

# Variants

is_one_task = Rubric(
    judge,
    {
        "same_goal": "All files in variants/ ask for the same end result, so that one solution is right for all of "
        "them.",
        "fewer_hints": "variants/2.md gives fewer hints than variants/1.md, and variants/3.md fewer than "
        "variants/2.md. variants/3.md reads like a short request from somebody who sees only the symptom.",
        "fair": "Whatever task/tests/test_outputs.py demands follows from each variant alone, together with what a "
        "capable person finds on the machine that task/environment/ describes or does by default. No variant has a "
        "sentence with two readings of which the tests refuse one.",
        "unified": "The tests check the logic of the task. They do not lean on the wording of one variant or on the "
        "way that task/solution/solve.sh takes, and every right solution passes.",
        "strict": "Each demand that the variants share has a test that observes what the system does. A careless "
        "solution fails, such as one that repairs only what shows first or writes a result by hand. No test is empty, "
        "skips itself or passes whatever it finds.",
    },
    name="one_task",
    points=4,
    minimum_each=3,
    reading=["variants/", "task/environment/", "task/solution/", "task/tests/"],
)

# Difficulty


def choose(tried: list[dict]) -> dict | None:
    """The variant that is solved least often, and of equals the one with the fewest hints. One with a flaw is out."""
    fair = [one for one in tried if one.get("failures") != "flaw_in_wording"]
    return min(fair, key=lambda one: (one["pass_rate"], -one["variant"]), default=None)
