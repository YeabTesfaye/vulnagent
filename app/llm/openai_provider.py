"""Any OpenAI-compatible chat completions API (OpenAI itself, or Ollama)."""

import json
import logging
from typing import Any

import openai

from app.llm.base import LLMError, LLMResponse, Message, ToolCall, ToolSpec

log = logging.getLogger(__name__)


class MalformedToolCall(ValueError):
    pass


def _to_api(system: str, messages: list[Message]) -> list[dict[str, Any]]:
    api: list[dict[str, Any]] = [{"role": "system", "content": system}]
    for message in messages:
        if message.role == "tool":
            api.append(
                {"role": "tool", "tool_call_id": message.tool_call_id, "content": message.content}
            )
        elif message.tool_calls:
            api.append(
                {
                    "role": "assistant",
                    "content": message.content or None,
                    "tool_calls": [
                        {
                            "id": c.id,
                            "type": "function",
                            "function": {"name": c.name, "arguments": json.dumps(c.arguments)},
                        }
                        for c in message.tool_calls
                    ],
                }
            )
        else:
            api.append({"role": message.role, "content": message.content})
    return api


def _parse(reply: Any, known: set[str]) -> LLMResponse:
    text = reply.content or ""
    calls = []
    for index, call in enumerate(reply.tool_calls or []):
        name = call.function.name
        try:
            arguments = json.loads(call.function.arguments or "{}")
        except json.JSONDecodeError as exc:
            raise MalformedToolCall(f"{name}: arguments are not JSON") from exc
        if name not in known or not isinstance(arguments, dict):
            raise MalformedToolCall(f"unknown tool or arguments: {name}")
        calls.append(ToolCall(id=call.id or f"call_{index}", name=name, arguments=arguments))
    # Small models sometimes type the call into the reply instead of using the API.
    if not calls and known and ("<tool_call>" in text or text.lstrip().startswith('{"name"')):
        raise MalformedToolCall("tool call written as text")
    return LLMResponse(text=text, tool_calls=tuple(calls))


class OpenAIProvider:
    name = "openai"
    temperature: float | None = None  # None leaves the server's default

    def __init__(self, model: str, api_key: str = "", client: Any = None) -> None:
        if client is None and not api_key:
            raise LLMError("LLM_PROVIDER=openai needs OPENAI_API_KEY.")
        self.model = model
        self._client = client or openai.OpenAI(api_key=api_key)

    def _request(self, system: str, messages: list[Message], tools: list[ToolSpec]) -> Any:
        request: dict[str, Any] = {"model": self.model, "messages": _to_api(system, messages)}
        if self.temperature is not None:
            request["temperature"] = self.temperature
        if tools:
            request["tools"] = [
                {
                    "type": "function",
                    "function": {
                        "name": t.name,
                        "description": t.description,
                        "parameters": t.parameters,
                    },
                }
                for t in tools
            ]
        try:
            return self._client.chat.completions.create(**request).choices[0].message
        except openai.OpenAIError as exc:
            raise self._explain(exc) from exc

    def _explain(self, exc: openai.OpenAIError) -> LLMError:
        return LLMError(f"{self.name} API error: {exc}")

    def complete(self, system: str, messages: list[Message], tools: list[ToolSpec]) -> LLMResponse:
        known = {t.name for t in tools}
        for _attempt in range(2):  # one retry for a malformed tool call
            try:
                return _parse(self._request(system, messages, tools), known)
            except MalformedToolCall as exc:
                # Logged so a test run can tell a dropped tool call from a refusal.
                log.warning("malformed tool call: %s", exc)
        # Still broken: answer without tools.
        reply = self._request(system, messages, [])
        return LLMResponse(text=reply.content or "Sorry, I could not complete that request.")
