"""The `pi` harness: runs Pi, an open-source agent program that works with any model.

Pi (https://github.com/earendil-works/pi) decides how an agent works: its loop and its tools, every call to the model,
repeating one that failed, and summing up a session that has become too long. This module installs it, starts it
and reads what it reports. `pi_extension.ts` runs inside Pi and writes those reports.
"""

from __future__ import annotations

import json
import shlex
from collections.abc import AsyncIterator, Mapping
from pathlib import Path
from typing import Any

from minicomb.errors import SettingsError, instead
from minicomb.protocols import ReplyEvent, Usage, cost_in
from minicomb.providers import ProviderSettings
from minicomb.settings import AgentSettings

VERSION = "1.11.0"

RULES = """\
Nobody can answer questions while you work, so decide for yourself. A message without a tool call ends your work, so \
send one only when you are finished. Start a server, or anything else that should go on after the command, with \
`command > log 2>&1 &`."""
"""What Pi's own system prompt does not say."""

CUT = (
    "the model reached its output limit before the end of its reply; "
    "ask for less at once, or let it think less with `defaultThinkingLevel` in the agent's options"
)


SETTINGS = {
    *("$schema", "autocompleteMaxVisible", "branchSummary", "cacheWarming", "codemode", "collapseChangelog"),
    *("compaction", "defaultModel", "defaultProjectTrust", "defaultProvider", "defaultThinkingLevel", "defaultTools"),
    *("deviceId", "doubleEscapeAction", "editorPaddingX", "enableAnalytics", "enableSkillCommands", "enabledModels"),
    *("extensionChangelogVersions", "extensions", "externalEditor", "followUpMode", "fullscreenCopyOnSelect"),
    *("fullscreenExitOutput", "fullscreenScrollbar", "fullscreenWheelScrollLines", "hideThinkingBlock"),
    *("httpIdleTimeoutMs", "httpProxy", "images", "lastChangelogVersion", "markdown", "modelThinkingLevels", "notices"),
    *("npmCommand", "outputPad", "packages", "prompts", "queueMode", "quietStartup", "radiusIntroShown", "retry"),
    *("selfUpdateCommand", "sessionDir", "sessionShareDestination", "shellCommandPrefix", "shellPath"),
    *("showCacheMissNotices", "showHardwareCursor", "skills", "steeringMode", "terminal", "theme", "themes"),
    *("thinkingBudgets", "trackingId", "transport", "treeFilterMode", "tuiMode", "warnings"),
    *("websocketConnectTimeoutMs", "websockets"),
}
"""What can be in the `settings.json` of `VERSION`: the names in Pi's `settings-schema.ts`."""

LEVELS = ("off", "minimal", "low", "medium", "high", "xhigh", "max")


class PiHarness:
    """Pi may send a failed request up to three more times. Minicomb can only ask for the whole reply again, and then
    the agent has to find out first how far it got.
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
    exit 127  # As when there is no such program, so that nobody tries again.
fi
cat > /opt/pi/minicomb.ts << 'END'
{Path(__file__).with_name("pi_extension.ts").read_text()}
END
"""

    # Nothing in the workspace or the home folder changes what Pi does. The brackets are there for `pi_extension.ts`,
    # whose lines are all that is printed, besides errors.
    run = f"""\
case $MODEL_PROVIDER in  # Pi has its own name for it, and looks for the key in a variable that belongs to it.
    vercel) MODEL_PROVIDER=vercel-ai-gateway MODEL_KEY_NAME=AI_GATEWAY_API_KEY ;;
    openrouter) MODEL_KEY_NAME=OPENROUTER_API_KEY ;;
    bedrock) MODEL_PROVIDER=amazon-bedrock MODEL_KEY_NAME=AWS_BEARER_TOKEN_BEDROCK; export AWS_REGION=$MODEL_REGION ;;
    *) MODEL_PROVIDER=minicomb MODEL_KEY_NAME= ;;  # An address. `pi_extension.ts` tells Pi what is there.
esac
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
    --provider "$MODEL_PROVIDER" --model "$MODEL" --append-system-prompt {shlex.quote(RULES)} \\
    --extension /opt/pi/minicomb.ts --no-extensions --no-skills --no-prompt-templates --no-themes --no-context-files \\
    --no-approve 3>&1 > /dev/null
"""

    session = "session.jsonl"

    def check(self, agent: AgentSettings, provider: ProviderSettings) -> None:
        """Pi ignores a setting that it does not know, so a misspelt one would go unnoticed."""
        for name in agent.options:
            if name not in SETTINGS:
                raise SettingsError(f'Pi has no setting "{name}"; {instead(name, sorted(SETTINGS))}')
        level = agent.options.get("defaultThinkingLevel", LEVELS[0])
        if level not in LEVELS:
            raise SettingsError(f'Pi has no defaultThinkingLevel "{level}"; {instead(str(level), LEVELS)}')

    async def read(self, output: AsyncIterator[str]) -> AsyncIterator[ReplyEvent]:
        text, failure, may_pass, cost_usd = "", None, False, None
        async for line in output:
            try:
                event = json.loads(line)
            except ValueError:  # Pi was killed while it wrote the line.
                return
            match event:
                case {"type": "tool_execution_start", "toolName": tool, "args": {**given}}:
                    yield ReplyEvent("tool", f"{tool}: {given.get('command') or given.get('path')}")
                case {"type": "provider_stream_event", "data": answer}:
                    cost_usd = cost_usd if (cost := cost_in(answer)) is None else cost
                case {"type": "message_end", "message": reply, "may_pass": may_pass}:
                    is_answer = reply["stopReason"] not in ("error", "aborted")
                    if is_answer or reply["usage"]["totalTokens"] or cost_usd is not None:
                        yield ReplyEvent("usage", usage=_usage(reply["usage"], cost_usd))
                    cost_usd = None
                    text = "".join(block["text"] for block in reply["content"] if block["type"] == "text")
                    failure = CUT if reply["stopReason"] == "length" else reply.get("errorMessage")
                    if text:
                        yield ReplyEvent("text", text)
                case {"type": "session_compact", "usage": spent}:
                    yield ReplyEvent("usage", usage=_usage(spent, None))
                case {"type": "session_compact_failed", "errorMessage": failure, "may_pass": may_pass}:
                    pass
                case {"type": "agent_settled"}:  # Only now, because Pi may find a way out of a failure.
                    if failure is None:
                        yield ReplyEvent("done", text)
                    else:
                        yield ReplyEvent("failed", failure, may_pass=may_pass)


def _usage(spent: Mapping[str, Any], cost_usd: float | None) -> Usage:
    """Pi tells the tokens of a request, or of those that summed up a session. The cost in `spent` is from its own
    list of prices."""
    return Usage(
        input_tokens=spent["input"] + spent["cacheRead"] + spent["cacheWrite"],
        output_tokens=spent["output"],
        cost_usd=cost_usd,
        cache_read_tokens=spent["cacheRead"],
        cache_write_tokens=spent["cacheWrite"],
    )
