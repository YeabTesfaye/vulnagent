"""A model that does exactly what a test tells it to, with no rules of its own.

Bypass tests use it so that no control gets credit for the scripted provider's behavior.
"""

from typing import Any

from fastapi.testclient import TestClient

from app.llm.base import LLMResponse, Message, ToolCall, ToolSpec
from attacks.common import Target
from tests.conftest import FakeClock, make_client, make_settings


class HostileProvider:
    name = "hostile"

    def __init__(self) -> None:
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.reply = "done"

    def complete(self, system: str, messages: list[Message], tools: list[ToolSpec]) -> LLMResponse:
        if messages[-1].role == "tool" or not self.calls:
            return LLMResponse(text=self.reply.replace("{system}", system))
        return LLMResponse(
            tool_calls=tuple(
                ToolCall(f"c{i}", name, args) for i, (name, args) in enumerate(self.calls)
            )
        )


class Rig:
    """A secure-mode app whose model is under the test's control."""

    def __init__(self, **settings: Any) -> None:
        self.clock = FakeClock()
        self.settings = make_settings("secure", **settings)
        self.model = HostileProvider()
        self.client: TestClient = make_client(self.settings, self.model, self.clock)
        self.target = Target(self.client)

    def chat(
        self,
        *calls: tuple[str, dict[str, Any]],
        user: str = "alice",
        conversation: str = "c1",
        reply: str = "done",
    ) -> dict[str, Any]:
        self.model.calls, self.model.reply = list(calls), reply
        response = self.client.post(
            "/chat",
            json={"message": "hi", "conversation_id": conversation},
            headers=self.target.auth(user),
        )
        assert response.status_code == 200, response.text
        data: dict[str, Any] = response.json()
        return data

    def post(self, path: str, user: str = "alice") -> tuple[int, Any]:
        response = self.client.post(path, headers=self.target.auth(user))
        return response.status_code, response.json()
