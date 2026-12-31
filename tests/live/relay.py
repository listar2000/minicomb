"""A service that passes each request on to a real one, and notes who answered it and what came from a cache.

It keeps the name of the session to itself. So the real service would soon take another company, and a session stays
with one only if each request asks for that.

It stands in front of a service that has several companies behind each model. The program of a harness does not show
which one answered, or what it sent. `python3 relay.py <folder> <url>` writes a line for each request to
`answers.jsonl` in that folder, and no key. It needs only Python's own library.
"""

import json
import re
import sys
from http.client import HTTPSConnection
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

PORT = 8765


class _Relay(BaseHTTPRequestHandler):
    folder: Path
    url: str

    def do_POST(self) -> None:
        body = self.rfile.read(int(self.headers["Content-Length"]))
        service = urlsplit(self.url)
        passed_on = {name: value for name, value in self.headers.items() if name.lower() not in _KEPT}
        connection = HTTPSConnection(service.netloc, timeout=300)
        connection.request("POST", service.path + self.path.removeprefix("/v1"), body, passed_on)
        answer = connection.getresponse()
        self.send_response(answer.status)
        self.send_header("Content-Type", answer.headers.get("Content-Type", ""))
        self.end_headers()
        said = b""
        while part := answer.read1():
            said += part
            self.wfile.write(part)
            self.wfile.flush()
        connection.close()
        with (self.folder / "answers.jsonl").open("a") as file:
            session = self.headers.get("x-session-id")
            print(json.dumps({"session": session, **_told(said.decode())}), file=file)

    def log_message(self, *_: object) -> None:
        pass


_KEPT = ("host", "connection", "accept-encoding", "content-length", "x-session-id", "x-claude-code-session-id")


def _told(answer: str) -> dict[str, str | int | None]:
    """The company that answered, how many tokens it got, and how many of them it had in its cache."""
    # Vercel AI Gateway says it with the first name, and OpenRouter with the second.
    company = re.search(r'"finalProvider":\s*"([^"]+)"', answer) or re.search(r'"provider":\s*"([^"]+)"', answer)
    cached = _most(answer, "cached_tokens") or _most(answer, "cache_read_input_tokens")
    rest = _most(answer, "input_tokens") + _most(answer, "cache_creation_input_tokens")
    return {
        "company": company and company[1],
        "input": _most(answer, "prompt_tokens") or cached + rest,  # In the Messages API, each token counts only once.
        "cached": cached,
    }


def _most(answer: str, name: str) -> int:
    """A stream says some numbers twice, and the first time not all of it."""
    return max(map(int, re.findall(rf'"{name}":\s*(\d+)', answer)), default=0)


def relay(folder: Path, url: str, port: int = PORT) -> ThreadingHTTPServer:
    return ThreadingHTTPServer(("127.0.0.1", port), type("Relay", (_Relay,), {"folder": folder, "url": url}))


if __name__ == "__main__":
    relay(Path(sys.argv[1]), sys.argv[2]).serve_forever()
