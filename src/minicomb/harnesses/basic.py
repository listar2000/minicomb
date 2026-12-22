"""The `basic` harness: a small loop with one tool, `bash`, that runs on this machine.

The model's key never enters the sandbox, and the sandbox needs only bash. The model gets long output with its middle
cut out, and a reply that its output limit cut off is continued.
"""

from __future__ import annotations

from minicomb.protocols import Endpoint, HarnessChat, Sandbox
from minicomb.settings import AgentSettings


class BasicHarness:
    async def open(self, sandbox: Sandbox, agent: AgentSettings, endpoint: Endpoint) -> HarnessChat:
        raise NotImplementedError
