"""The way from an agent to its model: a relay on the item's machine, outside of the box in which the agent works.

It passes on each request to the address in the settings, and puts in the key and the session's ID. From the answers it
notes what they say about tokens and costs. If the service has several companies behind a model, the one that gives the
session's first answer gives all of them, because by itself, a service takes another after an error or a pause. So a
program needs no code for any of this, and never has the key. The relay is a part of the process that runs the program
(`on_machine.run`), and ends with it.
"""

from __future__ import annotations

import json
import os
import socket
import time
from collections.abc import Callable, Mapping
from contextlib import suppress
from http.client import HTTPConnection, HTTPException, HTTPSConnection, IncompleteRead
from http.server import BaseHTTPRequestHandler
from socketserver import ThreadingTCPServer
from threading import Condition, Thread
from typing import Any
from urllib.parse import urlsplit

from minicomb.engine.secrets import Secrets
from minicomb.providers import ask_only, company_headers, company_in, has_companies

LAST_NOTES_S = 5
"""How long the relay waits for the end of answers when the program has ended."""

_ANSWERS = ("/chat/completions", "/messages", "/responses")
"""Requests that cost something, also if the answer does not say so."""

_OWN = {"host", "connection", "transfer-encoding", "content-length", "expect", "accept-encoding", "x-session-id"}
_OWN |= {"authorization", "x-api-key"}
"""The headers that each side of the relay has for itself."""


class Relay(ThreadingTCPServer):
    """It listens at `address` and serves only `client`, so no other box can use the key. `mark` begins its notes."""

    daemon_threads = True
    request_queue_size = 128  # The usual 5 are too few for an agent with many subagents, and the rest gets lost.

    def __init__(
        self,
        address: str,
        client: str,
        *,
        url: str,
        key: str,
        session: str,
        mark: str,
        service_name: str = "",
        company: str = "",
        companies: Mapping[str, str] | None = None,
        on_company: Callable[[str, str], None] = lambda model, company: None,
    ) -> None:
        """`service_name` is as in `ProviderSettings.service`. `company` is that of the settings, for all models.
        `companies` are those that the session has already, by model, and `on_company` hears of another."""
        super().__init__((address, 0), _Request)
        self.client, self.key, self.session, self.mark = client, key, session, mark
        self.service_name, self.company, self.companies = service_name, company, {**(companies or {})}
        self.on_company = on_company
        self.choosing: dict[str, _Request] = {}
        """The one that finds out the company, by model. Two at once could get two."""
        self.changed = Condition()
        self.service = urlsplit(url)
        self.secrets = Secrets([key])
        self.waiting: set[_Request] = set()
        """Requests about which there is no note yet."""
        # It still has the name of the service, because some programs know from it what the service can do.
        self.url = f"http://{address}:{self.server_address[1]}/{self.service.netloc}{self.service.path}"
        Thread(target=self.serve_forever, daemon=True).start()

    def verify_request(self, request: Any, client_address: Any) -> bool:
        return client_address[0] == self.client

    def handle_error(self, request: Any, client_address: Any) -> None:
        """One side hung up. The other side hears that from the connection."""

    def finish(self) -> None:
        """Wait a little for the answers that still come, and note what is known of the others."""
        limit = time.monotonic() + LAST_NOTES_S
        while self.waiting and time.monotonic() < limit:
            time.sleep(0.01)
        for request in [*self.waiting]:
            request.note()


class _Request(BaseHTTPRequestHandler):
    """A connection of the program, with one request after the other."""

    server: Relay  # ty: ignore[incompatible-mutable-override]
    protocol_version = "HTTP/1.1"
    disable_nagle_algorithm = True

    def pass_on(self) -> None:
        if "Transfer-Encoding" in self.headers:
            self.send_error(411)
            return
        body = self.rfile.read(int(self.headers.get("Content-Length", 0)))
        self.usage: dict[str, Any] = {}
        self.gateway: dict[str, Any] = {}
        self.is_answer = urlsplit(self.path).path.endswith(_ANSWERS)
        self.model = ""
        self.server.waiting.add(self)
        try:
            if self.is_answer and has_companies(self.server.service_name):
                body = self._held(body)
            if body is None:
                self.is_answer = False
                self.close_connection = True
            else:
                self._answer(body)
        finally:
            self._chosen("")
            self.note()

    do_GET = do_POST = pass_on

    def _held(self, body: bytes) -> bytes | None:
        """The request, so that only the company of the session answers it. As long as there is none, only one request
        for the model goes on, and the others wait until it finds the company out, ends, or is given up. Nothing, if
        nobody waits for an answer any more, or this is no request."""
        relay = self.server
        try:
            request = json.loads(body)
            self.model = str(request["model"])
        except (ValueError, LookupError, TypeError):
            self.send_error(400, explain="this is not JSON with a model")
            return None
        with relay.changed:
            while not self._is_given_up():
                if company := relay.company or relay.companies.get(self.model):
                    ask_only(company, request, relay.service_name)
                    return json.dumps(request).encode()
                first = relay.choosing.get(self.model)
                if not first or first._is_given_up():
                    relay.choosing[self.model] = self
                    return body
                relay.changed.wait(1)
        return None

    def _is_given_up(self) -> bool:
        """Whether the program has hung up, as it does before it tries again."""
        try:
            return self.connection.recv(1, socket.MSG_PEEK | socket.MSG_DONTWAIT) == b""
        except BlockingIOError:
            return False
        except OSError:
            return True

    def _chosen(self, company: str) -> None:
        """Let the other requests go on, all to `company` if this one found it."""
        relay = self.server
        with relay.changed:
            if is_first := relay.choosing.get(self.model) is self:
                del relay.choosing[self.model]
                relay.changed.notify_all()
            # One from the settings is remembered too, for when it is not there any more.
            if company and (is_first or relay.company) and relay.companies.get(self.model) != company:
                relay.companies[self.model] = company
                relay.on_company(self.model, company)

    def _answer(self, body: bytes) -> None:
        relay = self.server
        headers = {name: value for name, value in self.headers.items() if name.lower() not in _OWN}
        headers["x-session-id"] = relay.session
        headers |= company_headers(relay.service_name, urlsplit(self.path).path)
        if relay.key:
            headers["Authorization"] = f"Bearer {relay.key}"
        service_name = relay.service.netloc
        service = (HTTPSConnection if relay.service.scheme == "https" else HTTPConnection)(service_name)
        try:
            service.request(self.command, self.path.removeprefix(f"/{service_name}"), body or None, headers)
            answer = service.getresponse()
        except (OSError, HTTPException) as error:
            self.is_answer = False
            self.send_error(502, explain=f"{service_name} did not answer: {error}")
            return
        self.is_answer &= answer.status < 300
        self.send_response_only(answer.status, answer.reason)
        for name, value in answer.getheaders():
            if name.lower() not in _OWN:
                self.send_header(name, relay.secrets.clean(value))  # Some services repeat a key that they refuse.
        self.send_header("Transfer-Encoding", "chunked")
        self.end_headers()
        is_stream = "event-stream" in answer.headers.get("Content-Type", "")
        rest = b""
        while part := answer.read1(1 << 16):
            # Of a stream, whole lines go on at once. Anything else goes on when all of it is there.
            lines, end, rest = (rest + part).rpartition(b"\n") if is_stream else (b"", b"", rest + part)
            self._tell(lines + end, lines.split(b"\n"))
        if answer.length:  # It broke off, and the program has to notice that too. Without a length, `read1` raises it.
            raise IncompleteRead(b"", answer.length)
        self._tell(rest, [rest])
        self.wfile.write(b"0\r\n\r\n")

    def _tell(self, text: bytes, parts: list[bytes]) -> None:
        for part in parts:
            self._read(part)
        if told := self.server.secrets.clean_content(text):
            self.wfile.write(b"%x\r\n%b\r\n" % (len(told), told))

    def _read(self, part: bytes) -> None:
        """Take in what a line of a stream, or a whole answer, says about its cost and its company. Some of it may come
        at the start, and at the end only the rest."""
        if not any(name in part for name in (b'"usage"', b'"provider_metadata"', b'"provider"')):
            return
        with suppress(ValueError, TypeError, AttributeError):  # A service may write anything there.
            line = json.loads(part.removeprefix(b"data:"))
            said = line.get("response") or line.get("message") or line
            company = company_in(said) or company_in(line)
            if self.is_answer and company and company == self.server.secrets.clean(company):
                self._chosen(company)
            usage = said.get("usage") or (said.get("choices") or [{}])[0].get("usage") or {}  # Moonshot has it there.
            self.usage.update({name: it for name, it in usage.items() if it or name not in self.usage})
            gateway = (said.get("provider_metadata") or {}).get("gateway") or {}
            self.gateway.update({name: gateway[name] for name in ("gatewayCost", "cost") if name in gateway})

    def note(self) -> None:
        """Write what the request spent into the output of the program, at once and on a line that begins with the mark.
        It may land in the middle of another line."""
        with suppress(KeyError):  # There is a note already.
            self.server.waiting.remove(self)
            if self.usage or self.is_answer:
                said = {"usage": self.usage, "provider_metadata": {"gateway": self.gateway}}
                os.write(1, f"{self.server.mark}{json.dumps(said)}\n".encode())
