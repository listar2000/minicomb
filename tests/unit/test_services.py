"""Services that a pipeline's author writes, with public names only."""

import asyncio
import contextlib
import http.server
import io
import tarfile
import threading
from dataclasses import dataclass, replace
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
)
from minicomb.cli import main
from minicomb.engine import plugins
from minicomb.engine.preflight import check_settings
from minicomb.settings import ServiceSettings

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
    assert await asyncio.to_thread(main, ["show", str(world.out), "item", "1"]) == 0
    page = capsys.readouterr().out
    assert "drawing it 800 wide" in page
    assert "services/render/item-call-1" in page.replace("\n", "")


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
        await check_settings(plugins.Plugins(world.settings))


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
    is_waiting, sent = asyncio.Event(), []

    class Slow(Service[dict]):
        name = "slow"

        async def run(self, job: Job) -> int:
            sent.append((job.folder / "page.md").read_text())
            (job.folder / "page.md").unlink()
            is_waiting.set()
            await asyncio.sleep(0.3)  # Until the item knows that its machine is lost.
            if len(sent) == 1:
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
        item = await world.run_one(pipeline, {"page.md": "Otters."})
    assert (item.value, sent) == (2, ["Otters."] * 2), item.reason
    assert len(world.replies("writer")) == 2
