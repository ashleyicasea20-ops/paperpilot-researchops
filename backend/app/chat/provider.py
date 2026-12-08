"""Chat completion interface and explicit offline fake; never auto-select fake."""
from typing import Protocol


class ChatProvider(Protocol):
    async def complete(self, messages: list[dict[str, str]]) -> str: ...


class FakeChatProvider:
    def __init__(self, output='{"status":"answered","answer":"Evidence [S1]","citation_ids":["S1"]}', hook=None):
        self.output, self.hook, self.calls = output, hook, []

    async def complete(self, messages):
        self.calls.append(messages)
        if self.hook:
            self.hook()
        return self.output
