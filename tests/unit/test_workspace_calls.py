"""What a `Workspace` does whatever line it stands on: calls that nobody awaited, and checks that cannot await."""

import asyncio

import pytest

from minicomb.engine.waiting import in_own_thread
from minicomb.errors import FileProblem, MinicombError, Reject
from minicomb.workspace import Workspace, all_awaited, kept_version, waiting


class Shelf:
    """A line with files in a dictionary, for tests of what is in front of it."""

    def __init__(self, files):
        self.files = files

    async def names(self, folder, patterns):
        return sorted(self.files)

    async def read(self, folder, name):
        await asyncio.sleep(0)
        if name not in self.files:
            raise FileProblem(f"{name} is missing")
        return self.files[name]

    async def write(self, folder, name, content):
        self.files[name] = content.encode() if isinstance(content, str) else content

    async def copy(self, folder, source, to, *, of, of_folder):
        self.files[to] = of.files[source]

    def fork(self):
        return Shelf(dict(self.files))

    version = fork


@pytest.fixture
def ws():
    return Workspace(Shelf({"a": b"A", "b.json": b'{"b": 1}'}))


@pytest.mark.parametrize(
    "use",
    [
        lambda call: bool(call),
        lambda call: "x" in call,
        lambda call: call == "A",
        lambda call: call != "A",
        lambda call: list(call),
        lambda call: len(call),
        lambda call: call["b"],
        lambda call: call + "x",
        lambda call: "x" + call,
        lambda call: str(call),
        lambda call: f"{call}",
        lambda call: sorted([call, call]),
        lambda call: call.strip(),
    ],
)
def test_a_call_that_nobody_awaited_is_no_value(ws, use):
    with pytest.raises(
        (TypeError, AttributeError), match=r"`await` is missing before read\('a'\) at test_workspace_calls.py"
    ):
        use(ws.read("a"))


async def test_a_call_can_be_awaited_later_and_with_others(ws):
    later = ws.read("a")
    async with asyncio.TaskGroup() as group:
        task = group.create_task(ws.json("b.json"))
    async with asyncio.timeout(1):
        assert await asyncio.gather(later, ws.read("a")) == ["A", "A"]
    assert await asyncio.wait_for(ws.read("a"), 1) == "A"
    assert "finished" in repr(task), "asyncio can show it, for example when nobody asks for its error"
    assert task.result() == {"b": 1}


async def test_what_was_never_awaited_is_named_at_the_end(ws):
    with all_awaited():
        await ws.read("a")
        await asyncio.gather(*(ws.write(name, "x") for name in "cd"))

    with (
        pytest.raises(MinicombError, match=r"write\('e'\) at test_workspace_calls.py:\d+, write_json\('f'\)"),
        all_awaited(),
    ):
        ws.write("e", "x")
        ws.write_json("f", 1)
    assert "e" not in ws.line.files


async def test_a_call_that_is_missing_explains_a_rejection_and_no_other_error(ws):
    with pytest.raises(MinicombError, match="await") as error, all_awaited():
        ws.write("report", "x")
        await ws.read("report")
    assert not isinstance(error.value, Reject), "the content is not to blame"

    with pytest.raises(Reject, match="too long"), all_awaited():
        raise Reject("too long")
    with pytest.raises(ZeroDivisionError), all_awaited():
        ws.write("report", "x")
        _ = 1 / 0


async def test_each_task_and_block_answers_for_its_own_calls(ws):
    async def call(name):
        with all_awaited():
            await asyncio.sleep(0)
            if name:
                ws.write(name, "x")
            await asyncio.sleep(0)

    ended = await asyncio.gather(call("c"), call(None), call("d"), return_exceptions=True)
    assert ["write('c')" in str(ended[0]), ended[1], "write('d')" in str(ended[2])] == [True, None, True]


async def test_a_check_in_a_thread_has_a_workspace_that_waits(ws):
    def check(ws):
        assert ws.exists("a") and ws.read("a") == "A"
        before, fork = ws.version, ws.fork()
        ws.write("a", "new")
        fork.copy("a", "old", of=before)
        fork.copy("a", of=ws)
        assert (ws.read("a"), before.read("a"), fork.read("a"), fork.at(".").read("old")) == ("new", "A", "new", "A")
        with pytest.raises(FileProblem, match="missing"):
            ws.read("missing")
        with pytest.raises(AttributeError):
            ws.misspelt("a")
        return ws.files()

    with all_awaited():
        assert await in_own_thread(check, waiting(ws)) == ["a", "b.json"]
        # As many at once as there may be checks, so none can wait for a thread that another one has.
        many = [in_own_thread(lambda ws: ws.read("a"), waiting(ws)) for _ in range(100)]
        assert await asyncio.gather(*many) == ["new"] * 100


async def test_a_thread_ends_when_what_it_waits_for_is_cancelled(ws):
    never = asyncio.Event()
    waits = []

    async def read(folder, name):
        waits.append(asyncio.current_task())
        await never.wait()

    ws.line.read = read
    ended = []

    def check(ws):
        try:
            ws.read("a")
        except Exception:
            ended.append("caught")
        finally:
            ended.append("ended")

    checking = asyncio.create_task(in_own_thread(check, waiting(ws)))
    while not waits:
        await asyncio.sleep(0.01)
    waits[0].cancel()
    with pytest.raises(asyncio.CancelledError):
        await checking
    assert ended == ["ended"], "code that catches every error does not go on"


async def test_a_folder_of_the_record_can_be_read_like_a_version(tmp_path):
    (tmp_path / "kept/d").mkdir(parents=True)
    (tmp_path / "secret").write_text("secret")
    (tmp_path / "kept/d/a").write_text("A")
    (tmp_path / "kept/link").symlink_to("d/a")
    (tmp_path / "kept/out").symlink_to(tmp_path / "secret")
    kept = kept_version(tmp_path / "kept")

    assert await kept.files() == ["d/a", "link", "out"]
    assert await kept.at("d").files() == ["a"]
    assert await kept.read("link") == await kept.at("d").read("a") == "A"
    for name in ("out", "../secret", "d", "missing"):
        with pytest.raises(FileProblem):
            await kept.read(name)
    with pytest.raises(FileProblem):
        await kept.at("d").read("../../secret")
    copy = await kept.fetch("link", "out", "d/")
    assert sorted(path.name for path in copy.iterdir()) == ["d", "link"]
    (copy / "d/a").write_text("changed")
    assert await kept.read("d/a") == "A"
