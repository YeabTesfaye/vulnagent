"""Claude through the official `anthropic` SDK, with a manual tool loop."""

from typing import Any

import anthropic

from app.llm.base import LLMError, LLMResponse, Message, ToolCall, ToolSpec

# Models that accept server-side refusal fallbacks (a second model on a safety refusal).
_FALLBACK_MODELS = (
    "claude-fable-5-1",
    "claude-fable-5-2",
    "claude-opus-5",
    "claude-sonnet-5-5",
    "claude-sonnet-5-6",
)


def _to_api(messages: list[Message]) -> list[dict[str, Any]]:
    api: list[dict[str, Any]] = []
    for message in messages:
        if message.role == "tool":
            block = {
                "type": "tool_result",
                "tool_use_id": message.tool_call_id,
                "content": message.content,
            }
            # All results of one assistant turn go back in a single user message.
            if api and api[-1]["role"] == "user" and isinstance(api[-1]["content"], list):
                api[-1]["content"].append(block)
            else:
                api.append({"role": "user", "content": [block]})
        else:
            api.append({"role": message.role, "content": message.raw or message.content})
    return api


class AnthropicProvider:
    name = "anthropic"

    def __init__(self, model: str, api_key: str = "", client: Any = None) -> None:
        self.model = model
        # With no key the SDK resolves credentials itself (env var or `ant auth login`).
        self._client = client or anthropic.Anthropic(api_key=api_key or None)

    def complete(self, system: str, messages: list[Message], tools: list[ToolSpec]) -> LLMResponse:
        request: dict[str, Any] = {
            "model": self.model,
            "max_tokens": 16000,
            "system": system,
            "messages": _to_api(messages),
        }
        if tools:
            request["tools"] = [
                {"name": t.name, "description": t.description, "input_schema": t.parameters}
                for t in tools
            ]
        if self.model.startswith(_FALLBACK_MODELS):
            request["betas"] = ["server-side-fallback-2026-07-01"]
            request["fallbacks"] = "default"
        try:
            response = self._client.beta.messages.create(**request)
        except anthropic.AuthenticationError as exc:
            raise LLMError("Anthropic rejected the credentials. Check ANTHROPIC_API_KEY.") from exc
        except anthropic.APIStatusError as exc:
            raise LLMError(f"Anthropic API error {exc.status_code}: {exc.message}") from exc
        except anthropic.APIConnectionError as exc:
            raise LLMError("Could not reach the Anthropic API.") from exc
        except TypeError as exc:  # the SDK raises this when it finds no credentials
            raise LLMError("No Anthropic credentials. Set ANTHROPIC_API_KEY.") from exc

        if response.stop_reason == "refusal":
            return LLMResponse(text="The model declined to answer this request.")
        text = "".join(b.text for b in response.content if b.type == "text")
        # Run tools only on a clean tool_use stop: a truncated call must not execute.
        calls: tuple[ToolCall, ...] = ()
        if response.stop_reason == "tool_use":
            calls = tuple(
                ToolCall(id=b.id, name=b.name, arguments=dict(b.input))
                for b in response.content
                if b.type == "tool_use"
            )
        return LLMResponse(text=text, tool_calls=calls, raw=response.content if calls else None)
