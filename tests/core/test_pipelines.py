"""Small pipelines that use several parts of minicomb at once. They prove that the parts fit together."""

import importlib.util
import re
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

from minicomb import Agent, Reject, check, open_sandbox, step, verify
from tests.support.world import on_fakes, read_files


async def test_labels_in_each_language_are_checked_and_the_good_part_of_a_rejection_is_kept(world):
    @check
    def has_title(ws):
        if not ws.read("label.md").startswith("# "):
            yield "label.md has no title"

    @check
    def short(ws):
        if len(ws.read("label.md")) > 20:
            yield "label.md is too long for the wall"

    @check
    async def every_language(ws):
        for language in await ws.json("languages.json"):
            report = await verify(ws, [(has_title.at(language), short.at(language))])
            for problem in report.problems:
                yield problem

    @step
    async def labels(ws):
        try:
            await Agent("translator").work(ws, "Write each label.md.", until=[every_language], attempts=2)
        except Reject as rejection:
            await ws.copy("fr", of=rejection.version)
            return list(rejection.problems)
        return "complete"

    def translator(reply):
        reply.write("fr/label.md", "Le castor" if reply.number == 1 else "# Le castor")
        reply.write("de/label.md", "Der Biber wohnt am Fluss")

    world.agent("translator", translator)
    items = await world.run(labels, {"french": {"languages.json": ["fr"]}, "both": {"languages.json": ["fr", "de"]}})

    assert items["french"].value == "complete", items["french"].reason
    assert items["both"].value == ["de: label.md has no title", "de: label.md is too long for the wall"]
    assert items["both"].files == {"languages.json": '["fr", "de"]', "fr/label.md": "# Le castor"}
    again = [reply.message for reply in world.replies("translator") if reply.number == 2]
    assert len(again) == 2
    assert all("fr: label.md has no title" in message for message in again)


@on_fakes
async def test_a_check_renders_pages_in_a_sandbox_and_keeps_them_for_the_pipeline(world):
    @check(writes=["logs/", "site/"])
    async def renders(ws):
        async with open_sandbox(build=ws.at("pages")) as sandbox:
            result = await sandbox.exec("bash /pages/render.sh", timeout_s=20)
            if result.exit_code == 0:
                with TemporaryDirectory() as folder:
                    await sandbox.download("/pages/out", Path(folder, "site"))
                    await ws.copy(Path(folder, "site"))
        await ws.write("logs/render.log", result.stdout + result.stderr)
        if result.exit_code:
            yield "pages/render.sh failed; read logs/render.log"

    @step(writes=["site/index.html", "hours.txt"])
    async def website(ws):
        work = await Agent("designer").work(ws, "Write pages/ for the zoo.", writes="pages/", until=[renders])
        return work.attempts

    def designer(reply):
        if reply.number == 1:
            reply.write("hours.txt", "always")
            reply.write("pages/hours.html", "Open 9 to 5.")
            reply.write(
                "pages/render.sh", 'cd "$(dirname "$0")" && mkdir out && cat title.html hours.html > out/index.html'
            )
        else:
            if reply.read("hours.txt") == "9 to 5" and "title.html" in reply.read("logs/render.log"):
                reply.write("pages/title.html", "The zoo. ")

    world.agent("designer", designer)
    item = await world.run_one(website, {"hours.txt": "9 to 5", "pages/Dockerfile": "FROM web\nCOPY . /pages\n"})

    assert item.value == 2, item.reason
    assert (item.files["site/index.html"], item.files["hours.txt"]) == ("The zoo. Open 9 to 5.", "9 to 5")
    second = world.replies("designer")[1].message
    assert "hours.txt" in second and "read logs/render.log" in second, "it hears what was put back, and what is wrong"
    assert world.open_sandboxes == 0


async def test_the_first_pipeline_of_the_guide_works(world, monkeypatch):
    guide = (Path(__file__).parents[2] / "docs/pipelines.md").read_text()
    file = world.folder / "guide_example.py"
    file.write_text(re.search(r"```python\n(.+?)```", guide, re.DOTALL)[1])
    spec = importlib.util.spec_from_file_location(file.stem, file)
    example = importlib.util.module_from_spec(spec)
    monkeypatch.setitem(sys.modules, file.stem, example)
    spec.loader.exec_module(example)

    def author(reply):
        reply.write("question.md", reply.read("text.md").splitlines()[0])

    def reader(reply):
        assert sorted(read_files(reply.folder)) == ["question.md", "text.md"], "neither finds the other's answer"
        number = re.search(r"answers/(\d)\.txt", reply.message)[1]
        is_clear = reply.read("question.md") == "How many herons?"
        reply.write(f"answers/{number}.txt", "12" if is_clear or number == "1" else "13")

    world.agent("author", author)
    world.agent("reader", reader)
    text = "There are 12 herons and 13 owls."
    items = await world.run(
        example.quiz,
        {"clear": {"text.md": f"How many herons?\n{text}"}, "vague": {"text.md": f"How many?\n{text}"}},
    )

    clear, vague = items["clear"], items["vague"]
    assert clear.status == "done", clear.reason
    assert clear.files == {"question.md": "How many herons?", "answers/1.txt": "12", "answers/2.txt": "12"}
    assert vague.status == "rejected", vague.reason
    assert "'12'" in vague.problems[0] and "'13'" in vague.problems[0]
