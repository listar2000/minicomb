"""The `pi` harness: runs Pi, an open-source agent program that works with any model.

Pi (https://github.com/earendil-works/pi) decides how an agent works: its loop and its tools, repeating a request that
failed, giving the model its own reasoning back, and summing up a conversation that has become too long. This module
installs it, starts it and reads what it reports. `pi_extension.ts` runs inside Pi and writes those reports.
"""

from __future__ import annotations

import json
import shlex
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

from minicomb.protocols import TurnEvent, Usage

VERSION = "1.11.0"

RULES = """\
Nobody can answer questions while you work, so decide for yourself. A reply without a tool call ends your turn, so \
send one only when you are finished. A command has no time limit, so give a `timeout` to one that could hang, and \
start a server with `server > log 2>&1 &`."""
"""What Pi's own system prompt does not say."""

CUT = (
    "the model reached its output limit before the end of its reply; "
    "raise the limit in the agent's options, or let it think less"
)


class PiHarness:
    """Pi may send a failed request up to three more times. Minicomb can only repeat a whole turn, which is many
    requests, so one overload would cost all the work before it.
    """

    install = f"""\
case $(uname -m) in
    aarch64 | arm64) machine=arm64 ;;
    *) machine=x64 ;;
esac
mkdir -p /opt
curl -fsSL "https://github.com/earendil-works/pi/releases/download/v{VERSION}/pi-linux-$machine.tar.gz" |
    tar -xz -C /opt
if ! /opt/pi/pi --version; then
    echo "Pi does not run in this image. It needs glibc, which Alpine, for example, does not have." >&2
    exit 1
fi
cat > /opt/pi/minicomb.ts << 'END'
{Path(__file__).with_name("pi_extension.ts").read_text()}
END
"""

    # Nothing in the workspace or the home folder changes what Pi does. The brackets are there for `pi_extension.ts`,
    # whose lines are all that is printed, besides errors.
    run = f"""\
export MODEL MODEL_URL MODEL_KEY MODEL_OPTIONS PI_CODING_AGENT_DIR="$MEMORY/pi"
{{ printf '['; cat; printf ']'; }} | /opt/pi/pi --print --offline --session "$MEMORY/session.jsonl" \\
    --provider minicomb --model "$MODEL" --thinking off --append-system-prompt {shlex.quote(RULES)} \\
    --extension /opt/pi/minicomb.ts --no-extensions --no-skills --no-prompt-templates --no-themes --no-context-files \\
    --no-approve 3>&1 > /dev/null
"""

    session = "session.jsonl"

    async def read(self, output: AsyncIterator[str]) -> AsyncIterator[TurnEvent]:
        text, failure, may_pass = "", None, False
        async for line in output:
            try:
                event = json.loads(line)
            except ValueError:  # Pi was killed while it wrote the line.
                return
            match event:
                case {"type": "request", "usage": spent, "may_pass": may_pass}:
                    if spent is not None:
                        yield TurnEvent("usage", usage=_usage(spent))
                case {"type": "tool_execution_start", "toolName": tool, "args": {**given}}:
                    yield TurnEvent("tool", f"{tool}: {given.get('command') or given.get('path')}")
                case {"type": "message_end", "message": reply}:
                    text = "".join(block["text"] for block in reply["content"] if block["type"] == "text")
                    failure = CUT if reply["stopReason"] == "length" else reply.get("errorMessage")
                    if text:
                        yield TurnEvent("text", text)
                case {"type": "session_compact_failed", "errorMessage": failure}:
                    pass
                case {"type": "agent_settled"}:  # Only now, because Pi may find a way out of a failure.
                    if failure is None:
                        yield TurnEvent("reply", text)
                    else:
                        yield TurnEvent("failed", failure, may_pass=may_pass)


def _usage(spent: dict[str, Any]) -> Usage:
    return Usage(spent.get("prompt_tokens") or 0, spent.get("completion_tokens") or 0, spent.get("cost"))
