"""Small pipelines that use several parts of minicomb at once. They prove that the parts fit together."""

import asyncio
import json
import re

from minicomb import LLM, Agent, Reject, Rubric, check, open_sandbox, step, unchanged, verify
from minicomb.harbor import solve
from tests.support.world import score


async def test_a_menu_is_improved_until_it_is_good_or_the_rounds_run_out(world):
    tempting = Rubric(
        LLM("taster"),
        {"tempting": "It makes you hungry.", "honest": "It offers only what is in dishes.json."},
        points=5,
        minimum_each=3,
        minimum_total=8,
        reading=["menu.md", "dishes.json"],
    )

    @step(needs="dishes.json", makes=["menu.md", "scores.json"])
    async def menu(ws, rounds=3):
        cook = Agent("cook")
        await cook.work(ws, "Write menu.md.", makes="menu.md")
        for _ in range(rounds):
            report = await verify(ws, [tempting])
            if report.passed:
                break
            await cook.work(ws, "Improve menu.md:\n" + "\n".join(report.problems))
        else:
            report = await verify(ws, [tempting])
        ws.write_json("scores.json", dict(report.results[0].scores))
        return report.passed

    def cook(turn):
        version = int(turn.read("menu.md").split()[-1]) + 1 if turn.exists("menu.md") else 1
        turn.write("menu.md", f"{json.loads(turn.read('dishes.json'))[0]}, version {version}")

    def taster(request):
        dish, version = re.search(r"(soup|porridge), version (\d)", request.messages[-1].text).groups()
        points = 1 + int(version) if dish == "soup" else 2
        tempting = score(points, ("menu.md", f"{dish}, version {version}"), why=f"Version {version} is bland.")
        return {"tempting": tempting, "honest": score(4, ("dishes.json", dish))}

    world.agent("cook", cook)
    world.llm("taster", taster)
    items = await world.run(menu, {dish: {"dishes.json": [dish]} for dish in ["soup", "porridge"]})

    soup, porridge = items["soup"], items["porridge"]
    assert (soup.value, porridge.value) == (True, False), (soup.reason, porridge.reason)
    assert (soup.files["menu.md"], porridge.files["menu.md"]) == ("soup, version 3", "porridge, version 4")
    assert json.loads(soup.files["scores.json"]) == {"tempting": 4, "honest": 4}
    assert json.loads(porridge.files["scores.json"]) == {"tempting": 2, "honest": 4}
    assert len(world.requests("taster")) == 3 + 4
    messages = [turn.message for turn in world.turns("cook")]
    assert sum("Version 1 is bland." in message for message in messages) == 2


async def test_a_museum_tour_interrupted_in_one_room_goes_on_from_that_room(world):
    @step
    async def highlight(ws, room):
        return await LLM("curator").ask(f"What should nobody miss in the {room} room?")

    @step(needs="rooms.json", makes="tour.md")
    async def tour(ws):
        for room in ws.json("rooms.json"):
            await Agent("guide").work(ws, f"Add {await highlight(ws, room)} to tour.md.")
        return len(ws.read("tour.md").splitlines())

    def curator(request):
        return re.sub(r".* the (\w+) room.*", r"the \1 vase", request.messages[-1].text)

    def guide(turn):
        so_far = turn.read("tour.md") if turn.exists("tour.md") else ""
        turn.write("tour.md", so_far + re.search(r"Add (.+) to tour\.md", turn.message)[1] + "\n")

    world.llm("curator", curator)
    world.agent("guide", guide)
    rooms = {"museum": {"rooms.json": ["blue", "green", "red", "white"]}}
    await world.interrupt(tour, rooms, agent="guide", turn=3)
    assert "museum" not in world.outcomes(), "it has not ended"
    assert len(world.requests("curator")) == 3
    items = await world.run(tour, rooms)

    museum = items["museum"]
    assert museum.value == 4, museum.reason
    assert museum.files["tour.md"] == "the blue vase\nthe green vase\nthe red vase\nthe white vase\n"
    assert len(world.requests("curator")) == 4, "the third answer was saved"
    assert len(world.turns("guide")) == 5, "only the interrupted turn is repeated"
    assert world.open_sandboxes == 0


async def test_an_invitation_that_fits_its_card_is_copied_for_each_guest(world):
    @check
    def fits(ws, maximum=100):
        words = len(ws.read("card.md").split())
        if words > maximum:
            yield f"card.md has {words} words and room for {maximum}"

    @step(needs=["card.json", "guests.json"], makes=["cards/", "cards/index.json"])
    async def invitations(ws):
        maximum = ws.json("card.json")["words"]
        await Agent("writer").work(ws, "Write an invitation in card.md.", until=[fits.bind(maximum=maximum)])
        guests = ws.json("guests.json")
        for guest in guests:
            ws.copy("card.md", f"cards/{guest}.md")
        ws.write_json("cards/index.json", {"guests": len(guests)})

    drafts = ["We would be so very glad to see you.", "Come to tea."]
    world.agent("writer", lambda turn: turn.write("card.md", drafts[turn.number - 1]))
    item = await world.run_one(invitations, {"card.json": {"words": 5}, "guests.json": ["ada", "ben"]})

    assert item.status == "done", item.reason
    assert (item.files["cards/ada.md"], item.files["cards/ben.md"]) == ("Come to tea.", "Come to tea.")
    assert json.loads(item.files["cards/index.json"]) == {"guests": 2}
    assert "card.md has 9 words and room for 5" in world.turns("writer")[1].message


async def test_the_logs_of_trials_can_be_read_by_another_agent(world):
    @step(needs="puzzle/", makes="summary.md")
    async def measure(ws):
        trials = await solve(ws.at("puzzle"), Agent("solver"), times=2, replacements=1)
        await Agent("writer").work(ws, "Sum up the trials in summary.md.", reading={"trials": trials.logs})
        return {"valid": trials.valid, "pass_rate": trials.pass_rate}

    def writer(turn):
        logs = sorted(turn.reading.glob("trials/*/reward.txt"))
        turn.write("summary.md", ", ".join(f"{log.parent.name}: {log.read_text()}" for log in logs))

    world.agent("solver")
    world.trials([1, None, 0])
    world.agent("writer", writer)
    item = await world.run_one(measure, {"puzzle/instruction.md": "Open the box."})

    assert item.value == {"valid": 2, "pass_rate": 0.5}, item.reason
    assert item.files["summary.md"] == "trial-1: 1, trial-2: None, trial-3: 0"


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
        for language in ws.json("languages.json"):
            report = await verify(ws, [(has_title.at(language), short.at(language))])
            for problem in report.problems:
                yield problem

    @step(needs="languages.json")
    async def labels(ws):
        try:
            await Agent("translator").work(ws, "Write each label.md.", until=[every_language], attempts=2)
        except Reject as rejection:
            ws.adopt(rejection.workspace, "fr/")
            return list(rejection.problems)
        return "complete"

    def translator(turn):
        turn.write("fr/label.md", "Le castor" if turn.number == 1 else "# Le castor")
        turn.write("de/label.md", "Der Biber wohnt am Fluss")

    world.agent("translator", translator)
    items = await world.run(labels, {"french": {"languages.json": ["fr"]}, "both": {"languages.json": ["fr", "de"]}})

    assert items["french"].value == "complete", items["french"].reason
    assert items["both"].value == ["de: label.md has no title", "de: label.md is too long for the wall"]
    assert items["both"].files == {"languages.json": '["fr", "de"]', "fr/label.md": "# Le castor"}
    again = [turn.message for turn in world.turns("translator") if turn.number == 2]
    assert len(again) == 2
    assert all("fr: label.md has no title" in message for message in again)


async def test_a_check_renders_pages_in_a_sandbox_and_keeps_them_for_the_pipeline(world):
    @check(keeps=["logs/", "site/"])
    async def renders(ws):
        async with open_sandbox(build=ws.at("pages")) as sandbox:
            result = await sandbox.exec("bash /pages/render.sh", timeout_s=20)
            if result.exit_code == 0:
                await sandbox.download("/pages/out", ws.path / "site")
        ws.write("logs/render.log", result.stdout + result.stderr)
        if result.exit_code:
            yield "pages/render.sh failed; read logs/render.log"

    @step(needs="hours.txt", makes="site/index.html")
    async def website(ws):
        until = [(unchanged(ws, "hours.txt"), renders)]
        return (await Agent("designer").work(ws, "Write pages/ for the zoo.", until=until)).attempts

    def designer(turn):
        if turn.number == 1:
            turn.write("hours.txt", "always")
            turn.write("pages/hours.html", "Open 9 to 5.")
            turn.write(
                "pages/render.sh", 'cd "$(dirname "$0")" && mkdir out && cat title.html hours.html > out/index.html'
            )
        else:
            turn.write("hours.txt", "9 to 5")
            if "title.html" in turn.read("logs/render.log"):
                turn.write("pages/title.html", "The zoo. ")

    world.agent("designer", designer)
    item = await world.run_one(website, {"hours.txt": "9 to 5", "pages/Dockerfile": "FROM web\nCOPY . /pages\n"})

    assert item.value == 2, item.reason
    assert (item.files["site/index.html"], item.files["hours.txt"]) == ("The zoo. Open 9 to 5.", "9 to 5")
    second = world.turns("designer")[1].message
    assert "hours.txt" in second and "read logs/render.log" in second, "both entries of the group report"
    assert world.open_sandboxes == 0


async def test_four_sketches_are_drawn_at_once_and_only_the_best_is_adopted(world):
    lifelike = Rubric(LLM("critic"), {"lifelike": "You can tell that it is an otter."}, points=4)

    @step(makes="otter.svg")
    async def sketch(ws):
        await Agent("artist").work(ws, "Draw an otter in otter.svg.")

    @step
    async def pipeline(ws):
        sketches = [ws.fork() for _ in range(4)]
        await asyncio.gather(*(sketch(fork) for fork in sketches))
        reports = await asyncio.gather(*(verify(fork, [lifelike]) for fork in sketches))
        points = [report.results[0].scores["lifelike"] for report in reports]
        ws.adopt(sketches[points.index(max(points))], "otter.svg")
        return sorted(points)

    all_drawing = asyncio.Barrier(4)

    async def artist(turn):
        await asyncio.wait_for(all_drawing.wait(), 5)
        turn.write("otter.svg", f"Otter {turn.chat}")
        turn.write("scrap.txt", "A first try.")

    def critic(request):
        otter = re.search(r"Otter \d", request.messages[-1].text)[0]
        return {
            "lifelike": score({"Otter 1": 2, "Otter 2": 0, "Otter 3": 4, "Otter 4": 1}[otter], ("otter.svg", otter))
        }

    world.agent("artist", artist)
    world.llm("critic", critic)
    item = await world.run_one(pipeline, {"topic.md": "Otters"})

    assert item.value == [0, 1, 2, 4], item.reason
    assert item.files == {"topic.md": "Otters", "otter.svg": "Otter 3"}
