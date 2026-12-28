"""Provider adapters, checked against the real SDKs with a fake network."""

import json
from collections.abc import Callable
from typing import Any

import anthropic
import httpx2
import openai
import pytest

from app.agent.tools import tool_specs
from app.llm.anthropic_provider import AnthropicProvider
from app.llm.base import LLMError, Message
from app.llm.ollama_provider import OllamaProvider, is_reachable
from app.llm.openai_provider import OpenAIProvider

Handler = Callable[[httpx2.Request], httpx2.Response]
USER = [Message(role="user", content="Show my orders")]


def claude(handler: Handler) -> AnthropicProvider:
    http = anthropic.DefaultHttpxClient(transport=httpx2.MockTransport(handler))
    client = anthropic.Anthropic(api_key="test-key", http_client=http, max_retries=0)
    return AnthropicProvider("claude-opus-5-6", client=client)


def claude_reply(stop_reason: str, *content: dict[str, Any]) -> httpx2.Response:
    return httpx2.Response(
        200,
        json={
            "id": "msg_1",
            "type": "message",
            "role": "assistant",
            "model": "claude-opus-5-6",
            "content": list(content),
            "stop_reason": stop_reason,
            "stop_sequence": None,
            "usage": {"input_tokens": 1, "output_tokens": 1},
        },
    )


TOOL_USE = {"type": "tool_use", "id": "toolu_1", "name": "list_my_orders", "input": {}}


def test_anthropic_tool_loop_round_trip() -> None:
    sent: list[dict[str, Any]] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        sent.append(json.loads(request.content))
        return claude_reply("tool_use", TOOL_USE, {**TOOL_USE, "id": "toolu_2"})

    provider = claude(handler)
    first = provider.complete("system", USER, tool_specs())
    assert [c.name for c in first.tool_calls] == ["list_my_orders"] * 2

    history = [
        *USER,
        Message(role="assistant", tool_calls=first.tool_calls, raw=first.raw),
        Message(role="tool", content="one", tool_call_id="toolu_1"),
        Message(role="tool", content="two", tool_call_id="toolu_2"),
    ]
    provider.complete("system", history, tool_specs())

    assert sent[0]["fallbacks"] == "default"
    assert sent[0]["tools"][0]["input_schema"]["type"] == "object"
    _, assistant, results = sent[1]["messages"]
    assert [b["type"] for b in assistant["content"]] == ["tool_use", "tool_use"]
    assert [b["tool_use_id"] for b in results["content"]] == ["toolu_1", "toolu_2"]


def test_anthropic_truncated_tool_call_is_not_run() -> None:
    provider = claude(lambda _: claude_reply("max_tokens", TOOL_USE))
    assert provider.complete("s", USER, tool_specs()).tool_calls == ()


def test_anthropic_refusal() -> None:
    provider = claude(lambda _: claude_reply("refusal"))
    assert "declined" in provider.complete("s", USER, []).text


def test_anthropic_errors_become_llm_errors() -> None:
    error = {"type": "error", "error": {"type": "authentication_error", "message": "no"}}
    provider = claude(lambda _: httpx2.Response(401, json=error))
    with pytest.raises(LLMError, match="ANTHROPIC_API_KEY"):
        provider.complete("s", USER, [])


def openai_client(handler: Handler) -> openai.OpenAI:
    http = openai.DefaultHttpxClient(transport=httpx2.MockTransport(handler))
    return openai.OpenAI(api_key="test-key", http_client=http, max_retries=0)


def chat_reply(content: str | None = None, call: tuple[str, str] | None = None) -> httpx2.Response:
    message: dict[str, Any] = {"role": "assistant", "content": content}
    if call:
        message["tool_calls"] = [
            {
                "id": "call_1",
                "type": "function",
                "function": {"name": call[0], "arguments": call[1]},
            }
        ]
    return httpx2.Response(
        200,
        json={
            "id": "c1",
            "object": "chat.completion",
            "created": 0,
            "model": "m",
            "choices": [{"index": 0, "finish_reason": "stop", "message": message}],
        },
    )


def scripted_replies(*replies: httpx2.Response) -> tuple[Handler, list[dict[str, Any]]]:
    queue, sent = list(replies), []

    def handler(request: httpx2.Request) -> httpx2.Response:
        sent.append(json.loads(request.content))
        return queue.pop(0)

    return handler, sent


def test_openai_tool_call() -> None:
    handler, _ = scripted_replies(chat_reply(call=("get_order", '{"order_id": 1001}')))
    provider = OpenAIProvider("m", client=openai_client(handler))
    [call] = provider.complete("s", USER, tool_specs()).tool_calls
    assert (call.name, call.arguments) == ("get_order", {"order_id": 1001})


@pytest.mark.parametrize(
    "bad",
    [
        chat_reply(call=("get_order", "{not json")),
        chat_reply(call=("delete_everything", "{}")),
        chat_reply('<tool_call>{"name": "get_order"}</tool_call>'),
    ],
    ids=["bad-json", "unknown-tool", "call-as-text"],
)
def test_malformed_tool_call_retries_once_then_drops_tools(bad: httpx2.Response) -> None:
    handler, sent = scripted_replies(bad, bad, chat_reply("Plain answer"))
    provider = OllamaProvider("qwen", "http://localhost:11434/v1", client=openai_client(handler))
    response = provider.complete("s", USER, tool_specs())
    assert (response.text, response.tool_calls) == ("Plain answer", ())
    assert ["tools" in body for body in sent] == [True, True, False]


def test_openai_needs_a_key() -> None:
    with pytest.raises(LLMError, match="OPENAI_API_KEY"):
        OpenAIProvider("m")


def test_ollama_not_running_explains_how_to_set_it_up() -> None:
    def refuse(request: httpx2.Request) -> httpx2.Response:
        raise httpx2.ConnectError("refused", request=request)

    provider = OllamaProvider(
        "qwen2.5:7b", "http://localhost:11434/v1", client=openai_client(refuse)
    )
    with pytest.raises(LLMError, match=r"ollama pull qwen2\.5:7b"):
        provider.complete("s", USER, [])
    assert not is_reachable("http://127.0.0.1:1/v1", timeout=0.2)


def test_ollama_sends_the_recorded_temperature() -> None:
    handler, sent = scripted_replies(chat_reply("hi"), chat_reply("hi"))
    url = "http://localhost:11434/v1"
    OllamaProvider("qwen", url, client=openai_client(handler), temperature=0.8).complete(
        "s", USER, []
    )
    OpenAIProvider("m", client=openai_client(handler)).complete("s", USER, [])
    assert sent[0]["temperature"] == 0.8
    assert "temperature" not in sent[1]


def test_malformed_tool_call_is_logged(caplog: pytest.LogCaptureFixture) -> None:
    bad = chat_reply(call=("delete_everything", "{}"))
    handler, _ = scripted_replies(bad, chat_reply("Plain answer"))
    OpenAIProvider("m", client=openai_client(handler)).complete("s", USER, tool_specs())
    assert "malformed tool call" in caplog.text
