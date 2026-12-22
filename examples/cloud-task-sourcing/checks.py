"""What code can decide about an idea, so that the judge does not have to."""

from minicomb import Workspace, check


@check
def each_quote_is_in_its_source(ws: Workspace):
    sources = ws.files("sources/")
    used = set()
    for number, part in enumerate(ws.json("idea.json")["story"], start=1):
        name, quote = part["source"], part["quote"]
        if name not in sources:
            yield f"idea.json: step {number} of the story names {name}, which is not a file in sources/"
        elif len(_words(quote)) < 20:
            yield f"idea.json: the quote in step {number} of the story needs at least 20 characters"
        elif _words(quote) not in _words(ws.read(name)):
            yield f"idea.json: step {number} of the story quotes {quote[:80]!r}, which is not in {name}"
        used.add(name)
    for name in sources:
        if name not in used:
            yield f"{name} is not quoted anywhere; quote it, or delete it"
        if not ws.read(name).startswith(("https://", "http://")):
            yield f"{name} has to start with the address it comes from"


def _words(text: str) -> str:
    """`text` with every run of white space as one space, because pages break their lines in different places."""
    return " ".join(text.split())


@check
def only_uses_what_works(ws: Workspace):
    features = ws.json("emulator.json")["features"]
    for name in ws.json("idea.json")["task"]["uses"]:
        if name not in features:
            yield f"idea.json: the task uses {name!r}, which is not in emulator.json; it has {', '.join(features)}"
        elif not features[name]["works"]:
            yield f"idea.json: the task uses {name!r}, but in the emulator: {features[name]['note']}"
