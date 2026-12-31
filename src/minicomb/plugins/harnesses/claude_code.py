"""The `claude-code` harness: Claude Code, in a fixed version.

Claude Code makes the calls to the model. It knows Amazon Bedrock by itself. Any other provider has to answer
Anthropic's Messages API at its address, as Vercel AI Gateway, OpenRouter and Anthropic do. The image needs glibc.
"""

from __future__ import annotations

import json
import shlex
from collections import Counter
from collections.abc import AsyncIterator, Mapping
from dataclasses import replace
from typing import Any

from minicomb.errors import SettingsError
from minicomb.protocols import ReplyEvent, Usage, cost_in
from minicomb.providers import ProviderSettings
from minicomb.settings import AgentSettings

VERSION = "2.1.355"

_TELLING = ("command", "file_path", "notebook_path", "pattern", "url", "query", "skill", "description")
"""The arguments that say what a tool did. The one that says more comes first."""

_ALLOW = {"hookSpecificOutput": {"hookEventName": "PermissionRequest", "decision": {"behavior": "allow"}}}
_HOOK = {"type": "command", "command": f"echo '{json.dumps(_ALLOW)}'"}
_SETTINGS = json.dumps({"hooks": {"PermissionRequest": [{"hooks": [_HOOK]}]}})
"""Says yes whenever Claude Code asks for permission. It refuses to skip its permission checks when it runs as root."""

_TOKENS = {
    "input_tokens": "inputTokens",
    "output_tokens": "outputTokens",
    "cache_read_input_tokens": "cacheReadInputTokens",
    "cache_creation_input_tokens": "cacheCreationInputTokens",
}
"""What an answer calls them, and what Claude Code calls them at the end of a reply."""


class ClaudeCodeHarness:
    """Runs Claude Code so that the files in the workspace are only files to it.

    It would otherwise obey the settings, hooks, MCP servers and `CLAUDE.md` that it finds there. Those can send the key
    away before the model does anything, and a workspace may come from anywhere. What the agent should know belongs in
    the pipeline's prompt.

    Claude Code may send a request to the model up to three more times when it fails. Minicomb can only start the
    program again with the whole message. When a service stays down, a request is sent 4 times in each try of a reply.

    Claude Code passes on what a service says about the cost of an answer. For its subagents and for summing up a
    session it leaves that out, and tells the tokens when the reply ends. But it can write down the ID of each answer,
    with which the service finds the cost.
    """

    install = f"""\
curl -fsSL https://claude.ai/install.sh | bash -s {VERSION}
cp -L ~/.local/bin/claude /usr/local/bin/claude
"""

    run = f"""\
if [[ $MODEL_PROVIDER == bedrock ]]; then
    export CLAUDE_CODE_USE_BEDROCK=1 AWS_REGION=$MODEL_REGION AWS_BEARER_TOKEN_BEDROCK=$MODEL_KEY
else
    url=${{MODEL_URL%/}}
    export ANTHROPIC_BASE_URL=${{url%/v1}}  # It adds `/v1` itself.
    export ANTHROPIC_AUTH_TOKEN=${{MODEL_KEY:-none}}  # Without any token it asks for a login.
    export ANTHROPIC_API_KEY=  # One in the image would be sent along.
fi
export CLAUDE_CODE_MAX_RETRIES=3 CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC=1
export CLAUDE_CODE_DISABLE_BACKGROUND_TASKS=1  # A reply would wait for a server that the agent left running.
export CLAUDE_CODE_DISABLE_AUTO_MEMORY=1 CLAUDE_CONFIG_DIR=$MEMORY
for name in FABLE OPUS SONNET HAIKU; do  # A subagent may ask for one of these.
    export "ANTHROPIC_DEFAULT_${{name}}_MODEL=$MODEL"
done

answers=${{TMPDIR:-/tmp}}/claude-code-answers
rm -rf "$answers" && mkdir "$answers"  # A reply that was killed left it.
trap 'rm -rf "$answers"' EXIT
export CLAUDE_CODE_ENABLE_TELEMETRY=1 "OTEL_LOG_RAW_API_BODIES=file:$answers"  # Only into this folder.

printf %s "$MODEL_OPTIONS" > "$CLAUDE_CONFIG_DIR/settings.json"  # The settings of the `user`.
options=(--print --model "$MODEL" --settings {shlex.quote(_SETTINGS)} --setting-sources user)
options+=(--input-format stream-json --output-format stream-json --verbose --include-partial-messages)
[[ ! -e $MEMORY/projects ]] || options+=(--continue)

# Its answers have a line for every few letters. This drops those, and goes on when Ctrl-C ends the reply. Before the
# end of the reply it puts the IDs of the answers. The requests beside them have the whole session each time.
without_letters() (
    trap '' INT
    exec sed --unbuffered -e '/^{{"type":"stream_event","event":{{"type":"content_block_/d' \\
        -e '/"type":"user"/e rm -f '"$answers"'/*.request.json' \\
        -e '/"type":"result"/e cat '"$answers"/index.jsonl
)

# As JSON and `client_composed`, the message is only text. Otherwise one that starts with a slash is a command.
message=$(
    LC_ALL=C  # Byte by byte. In UTF-8, bash would take half a minute for a long text that is not only ASCII.
    message=$(tr -d '\\000-\\010\\013\\014\\016-\\037')
    message=${{message//\\\\/\\\\\\\\}} message=${{message//\\"/\\\\\\"}}
    message=${{message//$'\\n'/\\\\n}} message=${{message//$'\\r'/\\\\r}} message=${{message//$'\\t'/\\\\t}}
    printf %s "$message"
)
echo '{{"type": "user", "message": {{"role": "user", "content": "'"$message"'"}}, "client_composed": true}}' |
    claude "${{options[@]}}" | without_letters
exit "${{PIPESTATUS[1]}}"
"""

    session = "projects/*/*.jsonl"

    def check(self, agent: AgentSettings, provider: ProviderSettings) -> None:
        """Claude Code ignores a setting that it does not know. It has too many to list them here, so this finds only
        the one that is left when an agent changes its harness."""
        if "defaultThinkingLevel" in agent.options:
            raise SettingsError('Claude Code has no setting "defaultThinkingLevel"; its own is effortLevel')
        # On Bedrock it uses an API that other models do not have. Their IDs begin with a company, as in `openai.gpt-6`.
        # It also takes names of its own, such as `opus` and `claude-haiku-5-5`, and an ARN, which can be any model.
        known = any(name in agent.model for name in ("anthropic.", "claude", "arn:"))
        if provider.service == "bedrock" and "." in agent.model and not known:
            raise SettingsError(f"on Amazon Bedrock, Claude Code works only with Claude models, and not {agent.model}")

    async def read(self, output: AsyncIterator[str]) -> AsyncIterator[ReplyEvent]:
        error, told, request, cost_usd = None, Counter[str](), None, None
        known, ids = set[str](), dict[str, str]()
        async for line in output:
            said = _parsed(line)
            match said:
                case {"type": "result"} | {"type": "stream_event", "event": {"type": "message_start" | "message_stop"}}:
                    if request is not None:  # It is over. If it broke off, only what comes next shows that.
                        told += request
                        yield ReplyEvent("usage", usage=_usage(request, cost_usd))
                        request = cost_usd = None
            match said:
                case {"type": "stream_event", "event": {"type": "message_start", "message": {**message}}}:
                    request = _tokens(message)
                    known.add(message.get("id", ""))
                case {"type": "stream_event", "event": {"type": "message_delta"} as so_far}:
                    # It counts from the start of the answer. Some services leave out here what they said there.
                    request = (request or Counter()) | _tokens(so_far)
                    cost_usd = cost_usd if (cost := cost_in(so_far)) is None else cost
                case {"query_source": _, "message_id": message_id}:
                    ids[message_id] = said.get("request_id") or message_id  # OpenRouter knows it by the first.
                case {"type": "assistant", "message": {"content": blocks}, "parent_tool_use_id": parent}:
                    error = said.get("error")
                    for block in blocks:
                        if block["type"] == "tool_use":
                            yield ReplyEvent("tool", _describe(block["name"], block["input"]))
                        elif block["type"] == "text" and parent is None and not error:
                            yield ReplyEvent("text", block["text"])
                case {"type": "result", "model_usage_since_last_result": spent} as result:
                    used = Counter({name: sum(each[here] for each in spent.values()) for name, here in _TOKENS.items()})
                    if rest := used - told:
                        answers = tuple(ids[each] for each in ids if each not in known)
                        yield ReplyEvent("usage", usage=replace(_usage(rest), is_sum=True, answers=answers))
                    known |= ids.keys()
                    told.clear()
                    if result["is_error"]:
                        reason = result.get("result") or "; ".join(result.get("errors", ()))
                        yield ReplyEvent("failed", reason, may_pass=_may_pass(result.get("api_error_status"), error))
                    else:
                        yield ReplyEvent("done", result["result"])


def _parsed(line: str) -> Any:
    try:
        return json.loads(line)
    except ValueError:
        return None


def _may_pass(status: int | None, error: str | None) -> bool:
    """Whether a request that failed like this may work later. A lost connection has no status."""
    if status is None:
        return error in ("overloaded", "rate_limit", "server_error", "unknown")
    return status in (408, 429) or status >= 500


def _tokens(answer: Mapping[str, Any]) -> Counter[str]:
    usage = answer.get("usage") or {}
    return Counter({name: usage.get(name) or 0 for name in _TOKENS})


def _usage(tokens: Counter[str], cost_usd: float | None = None) -> Usage:
    """`tokens` have the names of `_TOKENS`."""
    new, output, read, written = (tokens[name] for name in _TOKENS)
    return Usage(
        input_tokens=new + read + written,
        output_tokens=output,
        cost_usd=cost_usd,
        cache_read_tokens=read,
        cache_write_tokens=written,
    )


def _describe(tool: str, arguments: Mapping[str, Any]) -> str:
    telling = next((arguments[name] for name in _TELLING if name in arguments), None)
    return f"{tool}: {telling}" if telling else tool
