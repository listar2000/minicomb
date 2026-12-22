"""The `claude-code` harness: Claude Code, in a fixed version.

The endpoint has to answer Anthropic's Messages API at the same address, as Vercel AI Gateway, OpenRouter and Anthropic
do. The image needs glibc.
"""

from __future__ import annotations

import json
import shlex
from collections.abc import AsyncIterator, Mapping
from typing import Any

from minicomb.protocols import TurnEvent, Usage

VERSION = "2.1.355"

_TELLING = ("command", "file_path", "notebook_path", "pattern", "url", "query", "skill", "description")
"""The arguments that say what a tool did. The one that says more comes first."""

_ALLOW = {"hookSpecificOutput": {"hookEventName": "PermissionRequest", "decision": {"behavior": "allow"}}}
_HOOK = {"type": "command", "command": f"echo '{json.dumps(_ALLOW)}'"}
_SETTINGS = json.dumps({"hooks": {"PermissionRequest": [{"hooks": [_HOOK]}]}})
"""Says yes whenever Claude Code asks for permission. It refuses to skip its permission checks when it runs as root."""


class ClaudeCodeHarness:
    """Runs Claude Code so that the files in the workspace are only files to it.

    It would otherwise obey the settings, hooks, MCP servers and `CLAUDE.md` that it finds there. Those can send the key
    away before the model does anything, and a workspace may come from anywhere. What the agent should know belongs in
    the pipeline's prompt.

    Claude Code may send a request to the model up to three more times when it fails. Minicomb can only repeat a whole
    turn, which is many requests, and the agent then forgets all that it learned in the turn. When a service stays
    down, a request is sent 4 times in each try of a turn.

    A turn's tokens leave out requests that Claude Code does not show, such as those of a subagent. Its cost is None
    when there was such a request, or when any other does not say what it cost.
    """

    install = f"""\
curl -fsSL https://claude.ai/install.sh | bash -s {VERSION}
cp -L ~/.local/bin/claude /usr/local/bin/claude
"""

    run = f"""\
url=${{MODEL_URL%/}}
export ANTHROPIC_BASE_URL=${{url%/v1}}  # It adds `/v1` itself.
export ANTHROPIC_AUTH_TOKEN=${{MODEL_KEY:-none}}  # Without any token it asks for a login.
export ANTHROPIC_API_KEY=  # One in the image would be sent along.
export CLAUDE_CODE_EXTRA_BODY=$MODEL_OPTIONS CLAUDE_CODE_MAX_RETRIES=3 CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC=1
export CLAUDE_CODE_DISABLE_BACKGROUND_TASKS=1  # A turn would wait for a server that the agent left running.
export CLAUDE_CODE_DISABLE_AUTO_MEMORY=1 CLAUDE_CONFIG_DIR=$MEMORY
for name in FABLE OPUS SONNET HAIKU; do  # A subagent may ask for one of these.
    export "ANTHROPIC_DEFAULT_${{name}}_MODEL=$MODEL"
done

options=(--print --model "$MODEL" --settings {shlex.quote(_SETTINGS)} --setting-sources "")
options+=(--input-format stream-json --output-format stream-json --verbose --include-partial-messages)
if [[ -e $MEMORY/projects ]]; then
    options+=(--continue)
    grep -h '"type":"cost-state"' "$MEMORY"/projects/*/*.jsonl | tail -n 1  # What the turns before this one spent.
fi

# As JSON and `client_composed`, the message is only text. Otherwise one that starts with a slash is a command.
message=$(
    LC_ALL=C  # Byte by byte. In UTF-8, bash would take half a minute for a long text that is not only ASCII.
    message=$(tr -d '\\000-\\010\\013\\014\\016-\\037')
    message=${{message//\\\\/\\\\\\\\}} message=${{message//\\"/\\\\\\"}}
    message=${{message//$'\\n'/\\\\n}} message=${{message//$'\\r'/\\\\r}} message=${{message//$'\\t'/\\\\t}}
    printf %s "$message"
)
echo '{{"type": "user", "message": {{"role": "user", "content": "'"$message"'"}}, "client_composed": true}}' |
    claude "${{options[@]}}" |
    {{
        trap '' INT  # What Claude Code still prints when it is interrupted has to come through.
        grep --line-buffered -v '"content_block_delta"'  # The text word by word. It comes in one piece as well.
    }}
exit "${{PIPESTATUS[1]}}"
"""

    session = "projects/*/*.jsonl"

    async def read(self, output: AsyncIterator[str]) -> AsyncIterator[TurnEvent]:
        costs: dict[str, float | None] = {}
        """What the endpoint says that each answer cost, by the answer's ID."""
        answer, error, before = "", None, 0
        async for line in output:
            match _parsed(line):
                case {"type": "cost-state", "modelUsage": models}:
                    before = _output_tokens(models)
                case {"type": "stream_event", "event": {"type": "message_start", "message": {"id": answer}}}:
                    costs[answer] = None
                case {"type": "stream_event", "event": {"type": "message_delta"} as delta}:
                    costs[answer] = _cost(delta)
                case {
                    "type": "assistant",
                    "message": {"id": id, "content": blocks},
                    "parent_tool_use_id": parent,
                } as said:
                    error = said.get("error")
                    for block in blocks:
                        if block["type"] == "tool_use":
                            yield TurnEvent("tool", _describe(block["name"], block["input"]))
                        elif block["type"] == "text" and parent is None and not error:
                            yield TurnEvent("text", block["text"])
                    if parent is None and not error:
                        # When a stream breaks off, Claude Code may ask for the answer in one piece, and then it does
                        # not pass on what that cost.
                        costs.setdefault(id, None)
                case {"type": "result", "is_error": True} as result:
                    reason = result.get("result") or "; ".join(result.get("errors", ()))
                    yield TurnEvent("failed", reason, may_pass=_may_pass(result.get("api_error_status"), error))
                case {"type": "result", "result": reply, "usage": tokens, "modelUsage": models}:
                    if _output_tokens(models) - before != tokens["output_tokens"]:
                        # It does not show every request, for example not those of a subagent or of a web search.
                        costs["another"] = None
                    yield TurnEvent("usage", usage=_usage(tokens, list(costs.values())))
                    yield TurnEvent("reply", reply)


def _parsed(line: str) -> Any:
    try:
        return json.loads(line)
    except ValueError:
        return None


def _cost(delta: Mapping[str, Any]) -> float | None:
    """What a request cost, which Vercel AI Gateway says in a place of its own."""
    cost = delta["usage"].get("cost", delta.get("provider_metadata", {}).get("gateway", {}).get("cost"))
    return None if cost is None else float(cost)


def _output_tokens(models: Mapping[str, Any]) -> int:
    """What all requests since the chat began took, by model."""
    return sum(model["outputTokens"] for model in models.values())


def _may_pass(status: int | None, error: str | None) -> bool:
    """Whether a request that failed like this may work later. A lost connection has no status."""
    if status is None:
        return error in ("overloaded", "rate_limit", "server_error", "unknown")
    return status in (408, 429) or status >= 500


def _usage(tokens: Mapping[str, int], costs: list[float | None]) -> Usage:
    return Usage(
        input_tokens=tokens["input_tokens"] + tokens["cache_creation_input_tokens"] + tokens["cache_read_input_tokens"],
        output_tokens=tokens["output_tokens"],
        cost_usd=None if None in costs else sum(cost for cost in costs if cost is not None),
    )


def _describe(tool: str, arguments: Mapping[str, Any]) -> str:
    telling = next((arguments[name] for name in _TELLING if name in arguments), None)
    return f"{tool}: {telling}" if telling else tool
