"""The `pi` harness: runs Pi, an open-source agent program that works with any model.

Pi (https://github.com/earendil-works/pi) decides how an agent works: its loop and its tools, every call to the model,
repeating one that failed, and summing up a conversation that has become too long. This module installs it, starts it
and reads what it reports. `pi_extension.ts` runs inside Pi and writes those reports.
"""

from __future__ import annotations

import json
import shlex
from collections.abc import AsyncIterator, Mapping
from pathlib import Path
from typing import Any

from minicomb.protocols import TurnEvent, Usage

VERSION = "1.11.0"

RULES = """\
Nobody can answer questions while you work, so decide for yourself. A reply without a tool call ends your turn, so \
send one only when you are finished. Start a server, or anything else that should go on after the command, with \
`command > log 2>&1 &`."""
"""What Pi's own system prompt does not say."""

CUT = (
    "the model reached its output limit before the end of its reply; "
    "ask for less at once, or let it think less with `defaultThinkingLevel` in the agent's options"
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
export MODEL MODEL_PROVIDER MODEL_URL MODEL_KEY_NAME MODEL_OPTIONS PI_CODING_AGENT_DIR="$MEMORY/pi"
export MODEL_KEY=${{MODEL_KEY:-none}}  # Without any, Pi does not call an address.
if [[ $MODEL_KEY_NAME && ${{!MODEL_KEY_NAME-}} != "$MODEL_KEY" ]]; then
    export "$MODEL_KEY_NAME=$MODEL_KEY"
else
    MODEL_KEY_NAME=  # It is in the sandbox because of `pass_env`, so the agent's commands should have it.
fi
mkdir -p "$PI_CODING_AGENT_DIR"
printf %s "$MODEL_OPTIONS" > "$PI_CODING_AGENT_DIR/settings.json"
{{ printf '['; cat; printf ']'; }} | /opt/pi/pi --print --offline --session "$MEMORY/session.jsonl" \\
    --provider "${{MODEL_PROVIDER:-minicomb}}" --model "$MODEL" --append-system-prompt {shlex.quote(RULES)} \\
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
                case {"type": "tool_execution_start", "toolName": tool, "args": {**given}}:
                    yield TurnEvent("tool", f"{tool}: {given.get('command') or given.get('path')}")
                case {"type": "message_end", "message": reply, "has_price": has_price, "may_pass": may_pass}:
                    if reply["usage"]["totalTokens"] or reply["stopReason"] not in ("error", "aborted"):
                        yield TurnEvent("usage", usage=_usage(reply["usage"], has_price))
                    text = "".join(block["text"] for block in reply["content"] if block["type"] == "text")
                    failure = CUT if reply["stopReason"] == "length" else reply.get("errorMessage")
                    if text:
                        yield TurnEvent("text", text)
                case {"type": "session_compact", "usage": spent, "has_price": has_price}:
                    yield TurnEvent("usage", usage=_usage(spent, has_price))
                case {"type": "session_compact_failed", "errorMessage": failure, "may_pass": may_pass}:
                    pass
                case {"type": "agent_settled"}:  # Only now, because Pi may find a way out of a failure.
                    if failure is None:
                        yield TurnEvent("reply", text)
                    else:
                        yield TurnEvent("failed", failure, may_pass=may_pass)


def _usage(spent: Mapping[str, Any], has_price: bool) -> Usage:
    """What Pi says about one request. It shows 0 as the cost when it has no price."""
    return Usage(
        input_tokens=spent["input"] + spent["cacheRead"] + spent["cacheWrite"],
        output_tokens=spent["output"],
        cost_usd=spent["cost"]["total"] or None if has_price else None,
    )
