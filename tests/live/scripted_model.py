"""A service that stands for a model. It runs in the agent's sandbox, gives the answers that a test has written, and
costs nothing.

It speaks the chat completions API and Anthropic's Messages API, so the real program of a harness can work with it.
`python3 scripted_model.py <folder>` takes one answer after the other from `answers.json` in that folder, and writes the
body of each request to `requests.jsonl` and its headers to `headers.jsonl`. It needs only Python's own library.
"""

import itertools
import json
import sys
from collections.abc import Iterable, Mapping
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from uuid import uuid4

PORT = 8765
INPUT_TOKENS, OUTPUT_TOKENS, COST_USD = 1000, 100, 0.25
"""What each answer says it spent. The second request costs twice as much as the first, and so on."""
COMPANY = "North"
"""Which company each answer says it is from, in the way of OpenRouter."""

type Answer = dict[str, Any]


def says(text: str) -> Answer:
    return {"text": text}


def runs(command: str) -> Answer:
    """Uses the harness's tool for commands, which has to be called `bash` or `shell`."""
    return {"command": command}


def asks_a_subagent(message: str) -> Answer:
    """Uses the tool of Claude Code for that."""
    return {"tool": "Agent", "arguments": {"description": "Look", "prompt": message}}


def refuses(status: int) -> Answer:
    return {"status": status}


def breaks_off() -> Answer:
    """A reply that ends in the middle of a line, as from a service in between that lost the one behind it."""
    return {"text": "Hello.", "whole": False}


class _Service(BaseHTTPRequestHandler):
    folder: Path
    numbers = itertools.count(1)

    def do_POST(self) -> None:
        request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        write = {"/v1/chat/completions": _chat_completion, "/v1/messages": _message}.get(self.path.partition("?")[0])
        if write is None:  # Some programs first ask for more than an answer.
            self._send(404, "application/json", "{}")
            return
        headers = {name.lower(): value for name, value in self.headers.items()}
        for name, of_request in (("requests", request), ("headers", headers)):
            with (self.folder / f"{name}.jsonl").open("a") as file:
                print(json.dumps(of_request), file=file)
        script = self.folder / "answers.json"
        answer, *rest = json.loads(script.read_text()) or [refuses(400)]
        script.write_text(json.dumps(rest))
        if "status" in answer:
            # Pi and Claude Code tell from both whether it may help to ask again.
            kind = "invalid_request_error" if answer["status"] < 500 else "api_error"
            error = {"type": "error", "error": {"type": kind, "message": f"refused with {answer['status']}"}}
            self._send(answer["status"], "application/json", json.dumps(error))
        else:
            cost_usd = next(self.numbers) * COST_USD
            reply = write(f"answer_{uuid4().hex}", answer, request, cost_usd)
            self._send(200, "text/event-stream", reply if answer.get("whole", True) else reply[:60])

    def _send(self, status: int, kind: str, body: str) -> None:
        self.send_response(status)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(body.encode())))
        self.end_headers()
        self.wfile.write(body.encode())


def _chat_completion(id: str, answer: Answer, request: Mapping[str, Any], cost_usd: float) -> str:
    if "text" in answer:
        message, reason = {"role": "assistant", "content": answer["text"]}, "stop"
    else:
        tool = _shell(tool["function"]["name"] for tool in request["tools"])
        function = {"name": tool, "arguments": json.dumps({"command": answer["command"]})}
        call = {"index": 0, "id": f"call_{id}", "type": "function", "function": function}
        message, reason = {"role": "assistant", "content": None, "tool_calls": [call]}, "tool_calls"
    usage = {"prompt_tokens": INPUT_TOKENS, "completion_tokens": OUTPUT_TOKENS, "cost": cost_usd}
    choice = {"index": 0, "delta": message, "finish_reason": reason}
    chunks = [{"id": id, "choices": [choice]}, {"id": id, "choices": [], "usage": usage, "provider": COMPANY}]
    return "".join(f"data: {line}\n\n" for line in [*map(json.dumps, chunks), "[DONE]"])


def _message(id: str, answer: Answer, request: Mapping[str, Any], cost_usd: float) -> str:
    if "text" in answer:
        block, delta = {"type": "text", "text": ""}, {"type": "text_delta", "text": answer["text"]}
        reason = "end_turn"
    else:
        tool = answer.get("tool") or _shell(tool["name"] for tool in request["tools"])
        arguments = answer.get("arguments") or {"command": answer["command"]}
        block = {"type": "tool_use", "id": f"toolu_{id}", "name": tool, "input": {}}
        delta = {"type": "input_json_delta", "partial_json": json.dumps(arguments)}
        reason = "tool_use"
    start = {"id": id, "type": "message", "role": "assistant", "model": request["model"], "content": []}
    start["provider"] = COMPANY
    usage = {"input_tokens": INPUT_TOKENS, "output_tokens": OUTPUT_TOKENS, "cost": cost_usd}
    events = [
        {"type": "message_start", "message": start | {"usage": usage | {"output_tokens": 0}}},
        {"type": "content_block_start", "index": 0, "content_block": block},
        {"type": "content_block_delta", "index": 0, "delta": delta},
        {"type": "content_block_stop", "index": 0},
        {"type": "message_delta", "delta": {"stop_reason": reason}, "usage": usage},
        {"type": "message_stop"},
    ]
    return "".join(f"event: {event['type']}\ndata: {json.dumps(event)}\n\n" for event in events)


def _shell(tools: Iterable[str]) -> str:
    return next(tool for tool in tools if tool.lower() in ("bash", "shell"))


if __name__ == "__main__":
    _Service.folder = Path(sys.argv[1])
    ThreadingHTTPServer(("127.0.0.1", PORT), _Service).serve_forever()
