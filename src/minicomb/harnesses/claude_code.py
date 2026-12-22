"""The `claude-code` harness: runs Claude Code inside the sandbox.

Claude Code calls the model itself, so the endpoint's key is in the sandbox for as long as the agent works.
"""

from __future__ import annotations

from minicomb.protocols import Endpoint, HarnessChat, Sandbox
from minicomb.settings import AgentSettings


class ClaudeCodeHarness:
    async def open(self, sandbox: Sandbox, agent: AgentSettings, endpoint: Endpoint) -> HarnessChat:
        raise NotImplementedError
