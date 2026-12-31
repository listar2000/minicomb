"""Fixtures for the unit tests."""

import importlib
import json
import os
import sys
from collections.abc import Awaitable, Callable, Iterator
from contextlib import suppress
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread
from time import sleep
from types import ModuleType

import pytest

from minicomb import verify

EXAMPLES = Path(__file__).parents[2] / "examples"


@pytest.fixture(scope="session", autouse=True)
def docker_that_answers(tmp_path_factory) -> Iterator[None]:
    """A run asks Docker for its number of CPUs before it starts, and no unit test should need Docker for that."""
    command = tmp_path_factory.mktemp("bin") / "docker"
    command.write_text("#!/bin/sh\necho 64\n")
    command.chmod(0o755)
    with pytest.MonkeyPatch.context() as patch:
        patch.setenv("PATH", str(command.parent), prepend=os.pathsep)
        yield


@pytest.fixture
def load_example(monkeypatch) -> Iterator[Callable[[str], ModuleType]]:
    """`load_example("cloud-task-sourcing")` imports the `pipeline.py` in that folder of `examples/`.

    Every example has a `pipeline.py`, and Python keeps the first module of a name. So after the test, it forgets those
    of the example.
    """

    def load(name: str) -> ModuleType:
        monkeypatch.syspath_prepend(EXAMPLES / name)
        return importlib.import_module("pipeline")

    yield load
    for name, module in list(sys.modules.items()):
        if (file := getattr(module, "__file__", None)) and Path(file).is_relative_to(EXAMPLES):
            del sys.modules[name]


@pytest.fixture
def problems(world) -> Callable[..., Awaitable[str]]:
    """`await problems(files, *checks)` is what `verify` finds in a workspace with these files, one a line."""

    async def problems(files, *checks) -> str:
        found = []

        async def use(ws):
            found.extend((await verify(ws, checks)).problems)

        await world.in_step(use, files)
        return "\n".join(found)

    return problems


@pytest.fixture
def service() -> Iterator[str]:
    """The address of a service that lists the model `small`. It also takes `hidden`, and `strict` with `max_tokens`. It
    never answers about `slow`, and only shows that it is still there.

    It refuses the key `sk-refused`, and repeats it, and does not show its list to `sk-limited`.
    """

    class Service(BaseHTTPRequestHandler):
        def _answer(self, status: int, body: str, kind: str = "application/json") -> None:
            key = self.headers["Authorization"]
            if key == "Bearer sk-refused" or (key == "Bearer sk-limited" and self.command == "GET"):
                status, body, kind = 401, json.dumps({"error": f"wrong key: {key}"}), "application/json"
            self.send_response(status)
            self.send_header("Content-Type", kind)
            self.end_headers()
            self.wfile.write(body.encode())

        def do_GET(self) -> None:
            self._answer(200, json.dumps({"data": [{"id": "small"}]}))

        def do_POST(self) -> None:
            asked = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            if asked["model"] == "hidden" or (asked["model"] == "strict" and "max_tokens" in asked):
                chunk = json.dumps({"choices": [{"delta": {"content": "yes"}, "finish_reason": "stop"}]})
                self._answer(200, f"data: {chunk}\n\ndata: [DONE]\n\n", "text/event-stream")
            elif asked["model"] == "slow":
                self._answer(200, "", "text/event-stream")
                with suppress(ConnectionError):
                    for _ in range(100):
                        self.wfile.write(b": still there\n\n")
                        sleep(0.05)
            else:
                self._answer(404, json.dumps({"error": {"message": "unknown model"}}))

        def log_message(self, *_) -> None:
            """Nothing, so that a test's output has only its own lines."""

    with ThreadingHTTPServer(("127.0.0.1", 0), Service) as server:
        Thread(target=server.serve_forever, daemon=True).start()
        yield f"http://127.0.0.1:{server.server_port}/v1"
        server.shutdown()
