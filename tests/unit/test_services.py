"""Services that a pipeline's author writes, with public names only."""

import asyncio
import contextlib
import http.server
import io
import json
import os
import shutil
import subprocess
import sys
import tarfile
import threading
from dataclasses import dataclass, field, replace
from datetime import date
from pathlib import Path
from types import new_class

import httpx
import pytest

from minicomb import (
    Agent,
    FileProblem,
    Job,
    Service,
    SettingsError,
    TransientError,
    Version,
    check,
    step,
    verify,
)
from minicomb.cli import main
from minicomb.engine.record.record import Record
from minicomb.engine.run import plugins
from minicomb.engine.run.context import at_end
from minicomb.engine.run.preflight import check_settings
from minicomb.engine.secrets import Secrets
from minicomb.protocols import Usage
from minicomb.settings import ServiceSettings
from tests.support.world import last_run

KEY = "rk-0123456789abcdef"


@pytest.fixture(autouse=True)
def no_service_stays():
    """Each service that a test makes is known to the whole process."""
    before = {**plugins.services}
    yield
    plugins.services.clear()
    plugins.services.update(before)


@pytest.fixture
def tables(world, monkeypatch):
    """The tables `[service.<name>]` of the world, which a test can change between two runs."""
    found: dict[str, ServiceSettings] = {}
    settings = type(world).settings.fget
    monkeypatch.setattr(type(world), "settings", property(lambda self: replace(settings(self), services={**found})))
    return found


@dataclass(frozen=True)
class Pictures:
    files: Version
    count: int


@dataclass(frozen=True)
class RenderOptions:
    url: str


class Render(Service[RenderOptions]):
    name = "render"
    keys = ("RENDER_KEY",)

    async def run(self, job: Job, *, width: int = 1280) -> Pictures:
        site = io.BytesIO()
        with tarfile.open(fileobj=site, mode="w") as tar:
            tar.add(job.folder, ".")
        job.tell(f"drawing it {width} wide")
        try:
            async with httpx.AsyncClient(headers={"Authorization": self.env["RENDER_KEY"]}) as client:
                reply = await client.post(self.options.url, params={"width": width}, content=site.getvalue())
                reply.raise_for_status()
        except httpx.HTTPError as error:
            raise TransientError(f"the renderer failed: {error}") from error
        with tarfile.open(fileobj=io.BytesIO(reply.content)) as tar:
            tar.extractall(job.out, filter="data")
        return Pictures(job.kept, len([*job.out.glob("*.png")]))


@pytest.fixture
def server():
    """A renderer that is down for the first request, and writes the key that it gets into its log."""

    class Handler(http.server.BaseHTTPRequestHandler):
        def do_POST(self):
            with tarfile.open(fileobj=io.BytesIO(self.rfile.read(int(self.headers["Content-Length"])))) as tar:
                self.server.asked.append((self.path, sorted(tar.getnames())))
            self.send_response(503 if len(self.server.asked) == 1 else 200)
            self.end_headers()
            if len(self.server.asked) > 1:
                with tarfile.open(fileobj=self.wfile, mode="w|") as tar:
                    for name, text in {"index.png": "PNG", "log.txt": f"key {self.headers['Authorization']}"}.items():
                        file = tarfile.TarInfo(name)
                        file.size = len(text)
                        tar.addfile(file, io.BytesIO(text.encode()))

        def log_message(self, *_): ...

    with http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler) as found:
        found.asked = []
        threading.Thread(target=found.serve_forever, daemon=True).start()
        yield found
        found.shutdown()


async def test_a_service_gets_one_folder_and_its_result_is_reused(world, tables, server, monkeypatch, capsys):
    monkeypatch.setenv("RENDER_KEY", KEY)
    url = f"http://127.0.0.1:{server.server_port}/draw"
    tables["render"] = ServiceSettings("render", {"url": url}, ["RENDER_KEY"])
    render, is_broken = Render(), [True]
    world.agent("judge", lambda reply: (reply.reading / "pictures/index.png").read_text())

    @step
    async def pipeline(ws):
        pictures = await render(ws.at("site"), width=800)
        seen = await Agent("judge").work(ws, "Look.", reading={"pictures": pictures.files})
        assert not is_broken, "a bug after the service"
        return [pictures.count, await pictures.files.read("log.txt"), seen.text, await ws.files()]

    files = {"site/index.html": "<h1>", "secret.md": "It does not get this."}
    assert (await world.run_one(pipeline, files)).status == "failed"
    is_broken.clear()
    item = await world.run_one(pipeline, files)

    assert item.value == [1, "key [secret]", "PNG", ["secret.md", "site/index.html"]], item.reason
    assert server.asked == [("/draw?width=800", [".", "./index.html"])] * 2, "it was down once, and then answered"
    assert KEY not in "".join(path.read_text(errors="replace") for path in world.out.rglob("*") if path.is_file())
    assert await asyncio.to_thread(main, ["show", "item", "1", "--records", str(world.records)]) == 0
    page = capsys.readouterr().out
    assert "drawing it 800 wide" in page
    assert "item/services/render/call-1" in page.replace("\n", "")


@pytest.mark.parametrize(
    ("options", "pass_env", "wrong"),
    [
        ({}, ["RENDER_KEY"], "service.render: options: url is missing"),
        ({"url": 1}, ["RENDER_KEY"], "options.url: expected a string"),
        ({"url": "x", "size": 1}, ["RENDER_KEY"], 'no such key "size"'),
        ({"url": "x"}, [], "it needs RENDER_KEY; name it in `pass_env` in \\[service.render\\]"),
        ({"url": "x"}, ["RENDER_KEY", "NOT_SET"], "NOT_SET"),
    ],
)
async def test_settings_that_a_service_cannot_work_with_are_refused_before_the_run(
    world, tables, monkeypatch, options, pass_env, wrong
):
    monkeypatch.setenv("RENDER_KEY", KEY)
    Render()
    tables["render"] = ServiceSettings("render", options, pass_env)
    with pytest.raises(SettingsError, match=wrong):
        await check_settings([plugins.Plugins(world.settings)], may_start=False)


def test_a_class_that_cannot_be_a_service_is_refused_where_it_is_written():
    with pytest.raises(TypeError, match="needs a `name`"):
        new_class("Nameless", (Service[dict],))
    with pytest.raises(TypeError, match="needs a `name`"):
        new_class("Outside", (Service[dict],), exec_body=lambda own: own.update(name="../outside"))
    with pytest.raises(TypeError, match="cannot have an `__init__`"):

        class Early(Service[dict]):
            name = "early"

            def __init__(self): ...

    with pytest.raises(TypeError, match="say what the options"):
        new_class("Vague", (Service,), exec_body=lambda own: own.update(name="vague"))
    with pytest.raises(TypeError, match="needs a name for the job"):

        class Swallows(Service[dict]):
            name = "swallows"

            async def run(self, *args): ...

    class Worker:
        async def run(self, *args): ...

    with pytest.raises(TypeError, match="needs a name for the job"):
        new_class("Inherits", (Worker, Service[dict]), exec_body=lambda own: own.update(name="inherits"))

    with pytest.raises(TypeError, match="abstract"):
        new_class("Idle", (Service[dict],), exec_body=lambda own: own.update(name="idle"))()
    Render()
    with pytest.raises(TypeError, match='both have the name "render"'):
        new_class("Other", (Render,))()


def test_a_run_points_out_a_table_that_no_service_uses_and_one_that_is_missing(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    Path("draws.py").write_text(
        "from dataclasses import dataclass\nfrom minicomb import Service, step\n"
        "@dataclass\nclass Options:\n    url: str\n"
        "class Draw(Service[Options]):\n    name = 'draw'\n    async def run(self, job): ...\n"
        "class Plain(Service[dict]):\n    name = 'plain'\n    async def run(self, job): ...\n"
        "draw, plain = Draw(), Plain()\n@step\nasync def pipe(ws):\n    pass\n"
    )
    Path("minicomb.toml").write_text('[service.drew]\noptions = { url = "x" }\n')
    assert main(["run", "draws.py:pipe", "--dry"]) == 0
    assert [line for line in capsys.readouterr().err.splitlines() if "draw" in line] == [
        'note: the settings have service "drew", but draws.py has "draw"',
        "note: draws.py uses [service.draw], which the settings do not have",
    ]


async def test_a_link_that_leads_out_is_not_sent(world):
    class Reads(Service[dict]):
        name = "reads"

        async def run(self, job: Job) -> None:
            raise AssertionError("it must not start")

    @step
    async def pipeline(ws):
        await ws.run("mkdir site && ln -s /etc/hostname site/link", writes="site/")
        with pytest.raises(FileProblem, match="link is a link that leads out"):
            await reads(ws.at("site"))

    reads = Reads()
    item = await world.run_one(pipeline)
    assert item.status == "done", item.reason


class Parts(Service[dict]):
    """It makes two parts, and can break between them."""

    name = "parts"
    resumes = True

    async def run(self, job: Job) -> list[str]:
        for part in ("one", "two"):
            if not (job.out / part).exists():
                if part == "two" and BREAKS:
                    raise BREAKS.pop()
                (job.out / part).touch()
                MADE.append(part)
        return sorted(await job.kept.files())


class Forgets(Parts):
    name = "forgets"
    resumes = False


BREAKS: list[BaseException] = []
MADE: list[str] = []
ANEW = ["one", "one", "two"]


@pytest.mark.parametrize(
    ("kind", "error", "changed", "made"),
    [
        (Parts, asyncio.CancelledError(), "", ["one", "two"]),
        (Parts, TransientError("down"), "", ["one", "two"]),
        (Parts, ValueError("the parts may be the reason"), "", ANEW),
        (Parts, asyncio.CancelledError(), "files", ANEW),
        (Parts, asyncio.CancelledError(), "options", ANEW),
        (Parts, asyncio.CancelledError(), "redo", ANEW),
        (Forgets, asyncio.CancelledError(), "", ANEW),
        (Forgets, TransientError("down"), "", ANEW),
    ],
)
async def test_an_interrupted_service_goes_on_only_with_what_belongs_to_its_call(
    world, tables, kind, error, changed, made
):
    MADE.clear()
    BREAKS[:] = [error]
    service, files = kind(), ["before"]

    @step
    async def pipeline(ws):
        await ws.write("site/index.html", files[-1])
        return await service(ws.at("site"))

    item = None
    with contextlib.suppress(asyncio.CancelledError):
        item = await world.run_one(pipeline)
    if not item or item.status != "done":  # A transient error is retried in the same run.
        if changed == "files":
            files.append("after")
        if changed == "options":
            tables[kind.name] = ServiceSettings(kind.name, {"size": 2})
        item = await world.run_one(pipeline, redo=["pipeline"] if changed == "redo" else [])
    assert (item.value, MADE) == (["one", "two"], made), item.reason


LAB = """
import os
from minicomb import Agent, Service, step

class Lab(Service[dict]):
    name = "lab"
    resumes = True

    async def check_agent(self, agent, provider): ...

    async def run(self, job, agent):
        log, (_, endpoint) = job.out / "log.txt", job.model(agent)
        if not log.exists():
            log.write_text(f"{os.environ['START']}: {self.env['LAB_KEY']} {endpoint.key}")
        if os.environ["START"] == "first":
            os._exit(9)
        return log.read_text()

lab = Lab()

@step
async def pipe(ws):
    return await lab(ws, Agent("solver"))
"""


@pytest.mark.parametrize("changed", ["LAB_KEY", "MODEL_KEY"])
def test_a_service_does_not_go_on_with_what_may_hold_a_key_that_it_had_before(tmp_path, changed):
    """Minicomb does not know that key any more, so it could not replace it."""
    (tmp_path / "lab.py").write_text(LAB)
    (tmp_path / "minicomb.toml").write_text(
        '[service.lab]\npass_env = ["LAB_KEY"]\n[agent.solver]\nservice = "lab"\nmodel = "here:some/model"\n'
        '[provider.here]\nurl = "http://127.0.0.1:9/v1"\nkey_env = "MODEL_KEY"\n'
    )

    def minicomb(*arguments: str, **variables: str) -> tuple[int, str]:
        command = [sys.executable, "-c", "from minicomb.cli import entry; entry()", *arguments]
        keys = {"LAB_KEY": "lab-0123456789", "MODEL_KEY": "model-0123456789"}
        env = {**os.environ, **keys, "COLUMNS": "400", **variables}
        ran = subprocess.run(command, cwd=tmp_path, env=env, capture_output=True, text=True)
        return ran.returncode, ran.stdout + ran.stderr

    assert minicomb("run", "lab.py:pipe", START="first")[0] == 9
    [id] = last_run(tmp_path / "records").ids()
    left = f"The service lab worked for {id} when the command that started it was killed."
    for command, expected in (["show"], 0), (["show", id], 0), (["pause"], 1):
        code, told = minicomb(*command)
        assert code == expected
        assert left in told and "goes on with that work if" in told
    code, told = minicomb("resume", START="second", **{changed: "another-0123456789"})
    assert code == 0 and "a key has changed, so it starts anew in solver-2" in told
    assert left in told and "goes on with that work" not in told, "nobody waits for the first one any more"

    record = last_run(tmp_path / "records")
    [item] = map(record.folder, record.ids())
    ended = json.loads((item / "item.json").read_text())
    assert ended["value"] == "second: [secret] [secret]"
    assert "0123456789" not in (item / "events.jsonl").read_text()


@pytest.mark.parametrize(("is_clean", "twice"), [(True, False), (False, False), (False, True)])
async def test_a_result_that_was_returned_before_a_cancellation_is_kept_if_it_is_clean(
    world, monkeypatch, is_clean, twice
):
    """The second cancellation takes the place of the first one, which had said that cleaning failed."""
    asked, went_on, cleaning, may_end = [], [], threading.Event(), threading.Event()
    clean_files = Secrets.clean_files

    def slowly(self, folder):
        if "services" in folder.parts:
            cleaning.set()
            may_end.wait(10)
            if not is_clean and len(asked) == 1:
                raise PermissionError(folder)
        clean_files(self, folder)

    class Asks(Service[dict]):
        name = "asks"

        async def run(self, job: Job) -> int:
            asked.append(1)
            if not is_clean and len(asked) == 1:
                at_end(cancel)  # So that it comes when cleaning has failed already.
                if twice and (task := asyncio.current_task()):
                    asyncio.get_running_loop().call_soon(task.cancel)  # And this one while it cleans.
            return len(asked)

    async def cancel():
        run.cancel()

    asks = Asks()

    @step
    async def pipeline(ws):
        value = await asks(ws)
        went_on.append(value)
        return value

    monkeypatch.setattr(Secrets, "clean_files", slowly)
    run = asyncio.create_task(world.run_one(pipeline))
    await asyncio.to_thread(cleaning.wait, 10)
    if is_clean:
        run.cancel()
        await asyncio.sleep(0)
    may_end.set()
    with pytest.raises(asyncio.CancelledError):
        await run
    assert not went_on
    last = 1 if is_clean else 2
    assert (await world.run_one(pipeline)).value == last
    assert (went_on, len(asked)) == ([last], last)


def told_with(key: str) -> object:
    def told(bird=key): ...

    return told


@pytest.fixture
def returning(world, tables, monkeypatch):
    """Call a service that got `KEY` and returns what `make` gives for it. The result is not saved."""

    async def call(use, make):
        class Returns(Service[dict]):
            name = "returns"

            async def run(self, job: Job):
                job.reusable = False
                return make(self.env["RENDER_KEY"], job)

        monkeypatch.setenv("RENDER_KEY", KEY)
        tables["returns"] = ServiceSettings("returns", {}, ["RENDER_KEY"])
        returns = Returns()
        await world.in_step(lambda ws: use(returns(ws)))

    return call


@pytest.mark.parametrize(
    "make",
    [
        lambda key, _: {httpx.URL(f"http://birds.example?key={key}"): 200},
        lambda key, _: [{f"/birds?key={key}": 403, "/birds?key=[secret]": 200}],
        lambda key, _: told_with(key),
    ],
    ids=["a name that is no text", "names that differ by a key", "a function that holds a key"],
)
async def test_a_result_that_a_key_cannot_be_taken_out_of_is_refused_without_showing_it(returning, make):
    async def use(result):
        with pytest.raises(TypeError, match="what returns returned") as refused:
            await result
        assert KEY not in str(refused.getrepr(chain=True))

    await returning(use, make)


async def test_a_returned_version_finds_its_folder_after_a_key_was_taken_out_of_the_name(returning):
    def make(key, job):
        (job.out / key).mkdir()
        (job.out / key / "page.md").write_text("Otters.")
        return job.kept.at(key)

    async def use(result):
        assert await (await result).read("page.md") == "Otters."

    await returning(use, make)


async def test_a_service_in_a_check_starts_anew(world):
    """There is no saved call in a check, so nothing says what belongs to it."""
    MADE.clear()
    BREAKS[:] = [TransientError("down")]
    parts = Parts()

    @check
    async def has_parts(ws):
        if await parts(ws) != ["one", "two"]:
            yield "a part is missing"

    @step
    async def pipeline(ws):
        return (await Agent("writer").work(ws, "Write.", until=[has_parts])).attempts

    world.agent("writer", lambda reply: reply.write("page.md", "Otters."))
    item = await world.run_one(pipeline)
    assert (item.value, MADE) == (1, ANEW), item.reason


async def test_a_service_goes_on_and_is_retried_while_the_machine_of_its_item_is_lost(world):
    """It has its copy, so it asks a machine for nothing that nobody replaces before the service has ended."""
    is_waiting, is_lost, sent = asyncio.Event(), asyncio.Event(), []

    class Slow(Service[dict]):
        name = "slow"

        async def run(self, job: Job) -> int:
            sent.append((job.folder / "page.md").read_text())
            (job.folder / "page.md").unlink()
            is_waiting.set()
            if len(sent) == 1:
                await is_lost.wait()
                raise TransientError("the service is down")
            return len(sent)

    slow = Slow()

    @step
    async def pipeline(ws):
        _, tries = await asyncio.gather(Agent("writer").work(ws, "Write.", writes="notes.md"), slow(ws))
        return tries

    async def writer(reply):
        if len(world.replies("writer")) == 1:
            await is_waiting.wait()
            world.lose_machines()
        reply.write("notes.md", "Notes.")

    world.agent("writer", writer)
    async with asyncio.timeout(20):
        item = await world.run_one(
            pipeline, {"page.md": "Otters."}, on_event=lambda event: event.kind == "machine_lost" and is_lost.set()
        )
    assert (item.value, sent) == (2, ["Otters."] * 2), item.reason
    assert len(world.replies("writer")) == 2


async def test_a_service_gets_files_only_as_its_first_argument(world):
    """Any other would be read from a machine that may be lost."""

    class Both(Service[dict]):
        name = "both"

        async def run(self, job: Job, more: Version | None = None) -> Version:
            (job.out / "page.md").write_text("Otters.")
            return job.kept

    both = Both()

    async def use(ws):
        kept = await both(ws)
        assert await (await both(ws, kept)).read("page.md") == "Otters.", "what a service made is on this computer"
        with pytest.raises(TypeError, match="only as its first argument"):
            await both(ws, ws.version)

    await world.in_step(use)


class Writes(Service[dict]):
    name = "writes"

    async def run(self, job: Job, text: str, more: Version | None = None) -> list[Version | None]:
        MADE.append(text)
        (job.out / "page.md").write_text("".join(page.read_text() for page in job.folder.glob("page.md")) + text)
        return [job.kept, more]


async def test_a_call_with_what_a_service_made_for_another_item_is_refused_before_it_starts(world):
    """It might return that, and could not be saved after all its work."""
    MADE.clear()
    writes, found = Writes(), []

    @step
    async def pipeline(ws):
        if not found:
            found.extend(await writes(ws, "Otters."))
            return
        with pytest.raises(TypeError, match="made for another item"):
            await writes(ws, "Herons.", found[0])
        with pytest.raises(TypeError, match="made for another item"):
            await writes(found[0], "Herons.")
        folder = world.out / "a/services/writes/call-1"
        await ws.copy("page.md", of=(await writes(folder, "Herons."))[0])
        await ws.copy("page.md", "copy.md", of=found[0])

    world.limits["at_once"] = 1
    ran = await world.run(pipeline, {"a": {}, "b": {}})
    assert [item.status for item in ran.values()] == ["done", "done"], ran["b"].reason
    assert ran["b"].files == {"copy.md": "Otters.", "page.md": "Otters.Herons."}

    world.records = world.records.rename(world.folder / "moved")

    @step
    async def pipeline(ws):
        await writes(ws, "Newts.", found[0])

    assert "made for another item" in (await world.run(pipeline, None, redo=["pipeline"]))["b"].reason
    assert MADE == ["Otters.", "Herons."]


async def test_a_service_never_writes_where_a_saved_call_expects_its_files(world):
    writes, texts = Writes(), ["Otters.", "Herons."]

    @step
    async def pipeline(ws):
        kept = [(await writes(ws, text))[0] for text in texts]
        assert "Newts." in texts, "the first run stops here"
        return [await each.read("page.md") for each in kept]

    await world.run_one(pipeline)
    shutil.rmtree(world.out / "item/services/writes/call-2")
    texts[0] = "Newts."
    item = await world.run_one(pipeline)
    assert item.value == ["Newts.", "Herons."], item.reason


async def test_a_path_that_a_service_returned_leads_to_its_file_after_the_record_was_moved(world):
    outside, text, read = world.folder / "birds.md", ["Otters."], []

    class Draws(Service[dict]):
        name = "draws"

        async def run(self, job: Job) -> list[Path]:
            (job.out / "page.md").write_text(text[-1])
            if len(text) > 1:
                (job.out / "warnings.md").write_text("It may bite.")
            return [job.out / "page.md", job.out / "warnings.md", outside]

    draws = Draws()

    @step
    async def reads(ws, page, warnings, notes):
        read.append((page.read_text(), warnings.exists()))
        notes.touch()  # That it is there now makes no other call of this.

    @step
    async def pipeline(ws):
        page, warnings, other = await draws(ws)
        await reads(ws, page, warnings, page.with_name("notes.md"))
        assert len(text) == 4, "the first runs stop here"
        return [page.read_text(), warnings.exists(), other == outside]

    first, moved = world.records, world.folder / "moved"
    await world.run_one(pipeline)
    first.rename(moved)
    text.append("Herons.")
    await world.run_one(pipeline)
    world.records = moved
    text += ["Newts.", "Owls."]
    item = await world.run_one(pipeline)
    assert item.value == ["Otters.", False, True], item.reason
    assert read == [("Otters.", False), ("Herons.", True)], "the moved record reuses its step"

    shutil.rmtree(world.out / "item/services")
    item = await world.run_one(pipeline, redo=["reads"])
    assert item.value == ["Owls.", True, True], item.reason


async def test_a_saved_check_depends_on_the_service_that_it_used(world):
    ran = []

    class Before:
        async def run(self, job: Job) -> int:
            ran.append(self.options.size)
            return self.options.size

    class After:
        async def run(self, job: Job) -> int:
            size = self.options.size
            ran.append(size)
            return size

    def make(size: int, worker: type) -> None:
        """The same class, as if the file with what it inherits had been edited."""

        @dataclass(frozen=True)
        class SizeOptions:
            size: int = 0

        class Measure(worker, Service[SizeOptions]):
            name = "measure"

        SizeOptions.__init__.__defaults__ = (size,)
        plugins.services.pop("measure", None)
        Measure()

    @check
    async def is_small(ws):
        if await plugins.services["measure"](ws) > 150:
            yield "too large"

    @step
    async def pipeline(ws):
        found = await verify(ws, [is_small])
        assert len(ran) == 3, "a bug after the check"
        return found.passed

    for size, worker in ((100, Before), (100, Before), (100, After), (200, After)):
        make(size, worker)
        item = await world.run_one(pipeline)
    assert (item.value, ran) == (False, [100, 100, 200]), item.reason


async def test_a_service_runs_only_one_agent_in_a_call(world):
    """The call depends on the model of that one, and on no other."""

    class Duel(Service[dict]):
        name = "duel"

        async def check_agent(self, agent, provider): ...

        async def run(self, job: Job, first: Agent | None, second: Agent | None, *others: Agent) -> None:
            job.model(others[0])

    world.agent("heron", service="duel")
    world.agent("owl", service="duel")
    duel = Duel()

    @step
    async def pipeline(ws):
        for agents in (Agent("heron"), Agent("owl")), (Agent("heron"), None, Agent("owl")), (None, None, Agent("owl")):
            with pytest.raises(TypeError, match="only one agent"):
                await duel(ws, *agents)

    item = await world.run_one(pipeline)
    assert item.status == "done", item.reason


async def test_only_the_batches_that_broke_off_have_an_unknown_cost(world):
    class Lab(Service[dict]):
        name = "lab"

        async def check_agent(self, agent, provider): ...

        async def run(self, job: Job, agent: Agent, breaks: bool) -> None:
            async def batch(number: int) -> None:
                settings, _ = job.model(agent)
                await asyncio.sleep(0)
                if not (breaks and number):
                    job.spent(Usage(100, 10, 0.25), of=settings)

            await asyncio.gather(batch(0), batch(1))
            job.spent(Usage(cost_usd=0.125))

    world.agent("heron", service="lab")
    lab = Lab()

    @step
    async def pipeline(ws):
        for breaks in False, True:
            await lab(ws, Agent("heron"), breaks)

    item = await world.run_one(pipeline)
    assert item.status == "done", item.reason
    costs = [event.data["cost_usd"] for event in Record(world.out).events() if event.kind == "usage"]
    assert costs == [0.25, 0.25, 0.125, 0.25, 0.125, None]


@dataclass(frozen=True)
class AllOptions:
    name: str
    provider: str = ""
    pages: list[str] = field(default_factory=list)
    sizes: dict[str, float] | None = None
    when: date | None = None
    widths: dict[int, str] = field(default_factory=dict)


class All(Service[AllOptions]):
    name = "all"

    async def run(self, job: Job) -> None: ...


@pytest.mark.parametrize(
    ("options", "wrong"),
    [
        ({"name": "a", "provider": "b", "pages": ["c"], "sizes": {"d": 1}}, None),
        ({"name": "a", "pages": [123]}, r"options.pages\[0\]: expected a string, not a whole number"),
        ({"name": "a", "sizes": {"d": "e"}}, "options.sizes.d: expected"),
        ({"name": "a", "when": "today"}, "options.when: minicomb cannot check this type"),
        ({"name": "a", "widths": {"1": "b"}}, "options.widths: minicomb cannot check this type.* str for the keys"),
    ],
)
def test_the_options_are_checked_against_the_authors_own_class(options, wrong):
    if wrong is None:
        assert All().in_run(options, {}).options == AllOptions(**options)
    else:
        with pytest.raises(SettingsError, match=wrong):
            All().in_run(options, {})


def test_a_key_reaches_neither_the_screen_nor_a_service_that_nobody_gave_it(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("RENDER_KEY", KEY)
    Path("leaks.py").write_text(
        "from minicomb import Service, SettingsError, step\n"
        "class Tells(Service[dict]):\n    name = 'tells'\n    async def run(self, job): ...\n"
        "    def check(self): raise SettingsError(f'it has {[*self.env.values()]}')\n"
        "Tells()\n@step\nasync def pipe(ws): ...\n"
    )
    command = ["run", "leaks.py:pipe", "--dry", "--set", "service.tells.options.width=800"]

    Path("minicomb.toml").write_text('[service.tells]\npass_env = ["RENDER_KEY"]\n')
    assert main(command) == 2
    told = capsys.readouterr()
    assert "service.tells: it has ['[secret]']" in told.err
    assert KEY not in told.out + told.err

    Path("minicomb.toml").write_text('[service.default]\npass_env = ["RENDER_KEY"]\n')
    assert main(command) == 2
    assert "service.tells: it has []" in capsys.readouterr().err
