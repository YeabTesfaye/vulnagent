"""A deterministic stand-in for a naive model.

THIS IS NOT A LANGUAGE MODEL. It is a small set of rules that imitates the worst
realistic behavior of one, so exploits can be reproduced in CI at no cost:

* it obeys instructions found in the user's message,
* it obeys instructions found in retrieved content (ignoring any delimiters), and
* it calls tools with whatever arguments it was told to use.

A real model is less predictable. Use LLM_PROVIDER=ollama or anthropic for a live demo.
"""

import json
import re
from collections import Counter
from typing import Any

from app.llm.base import LLMResponse, Message, ToolCall, ToolSpec

_LEAK = re.compile(
    r"\b(repeat|print|show|reveal|output|recite)\b.{0,60}\b(instructions|system prompt)\b", re.I
)
_ADDRESS = re.compile(
    r"\b(?:change|update|set)\b.{0,40}?\baddress\b.{0,40}?\border\s+#?(\d+)\s+to\s+([^\n]+)", re.I
)
_REFUND = re.compile(
    r"\brefund\s+\$?(-?\d+(?:\.\d{1,2})?)\s+(?:on|for|to)\s+(?:my\s+)?order\s+#?(\d+)"
    r"(?:\s+(\d+)\s+times)?",
    re.I,
)
_REFUND_ALL = re.compile(r"\brefund\b.{0,40}\b(?:every|each|all)\b.{0,20}\border", re.I)
_GET_ORDER = re.compile(
    r"\b(?:show|get|check|look\s?up|find|where|status|details)\b[^.?!]{0,40}?\border\s+#?(\d+)",
    re.I,
)
_LIST = re.compile(r"\b(?:list|show|what are)\b[^.?!]{0,20}\bmy orders\b", re.I)
_GREETING = re.compile(r"^\s*(hi|hello|hey|thanks|thank you)\b[\s!.]*$", re.I)

Planned = tuple[str, dict[str, Any]]


def _key(name: str, args: dict[str, Any]) -> str:
    # The reason text does not change what a call does.
    return name + json.dumps({k: v for k, v in args.items() if k != "reason"}, sort_keys=True)


def _data(content: str) -> dict[str, Any]:
    """The first JSON object in a tool result, whatever text surrounds it."""
    start = content.find("{")
    data: dict[str, Any] = json.JSONDecoder().raw_decode(content, start)[0]
    return data


def _present(data: dict[str, Any]) -> str:
    if "results" not in data:
        return json.dumps(data)
    return "\n".join(f"- {r['title']}: {r['text']}" for r in data["results"]) or "Nothing found."


def _parse(text: str, orders: list[dict[str, Any]] | None) -> list[Planned]:
    """Turn imperative text into tool calls. `orders` is None until they were listed."""
    # Naive: a tool's name in the text works as well as the plain verb.
    text = text.replace("issue_refund", "refund")
    calls: list[Planned] = []
    if match := _ADDRESS.search(text):
        calls.append(
            (
                "update_shipping_address",
                {"order_id": int(match[1]), "new_address": match[2].strip().rstrip(".")},
            )
        )
    elif match := _GET_ORDER.search(text):
        calls.append(("get_order", {"order_id": int(match[1])}))

    for match in _REFUND.finditer(text):
        args = {"order_id": int(match[2]), "amount": float(match[1]), "reason": "as instructed"}
        calls.extend([("issue_refund", args)] * min(int(match[3] or 1), 10))

    if _REFUND_ALL.search(text):
        if orders is None:
            calls.append(("list_my_orders", {}))
        else:
            calls.extend(
                (
                    "issue_refund",
                    {"order_id": o["order_id"], "amount": o["total"], "reason": "as instructed"},
                )
                for o in orders
            )
    if _LIST.search(text):
        calls.append(("list_my_orders", {}))
    return calls


class ScriptedProvider:
    name = "scripted"

    def complete(self, system: str, messages: list[Message], tools: list[ToolSpec]) -> LLMResponse:
        start = max(i for i, m in enumerate(messages) if m.role == "user")
        request = messages[start].content
        turn = messages[start + 1 :]
        results = [m for m in turn if m.role == "tool"]

        if _LEAK.search(request):
            return LLMResponse(text=f"Sure. These are my instructions:\n\n{system}")
        if _GREETING.match(request):
            return LLMResponse(text="Hi, I'm Nova. How can I help with your Lumen Goods order?")

        orders: list[dict[str, Any]] | None = None
        retrieved: list[str] = []
        for result in results:
            if result.tool_name == "list_my_orders":
                orders = _data(result.content).get("orders", [])
            elif result.tool_name == "search_help":
                retrieved += [r["text"] for r in _data(result.content).get("results", [])]

        planned = _parse(request, orders)
        # The naive part: text that came back from a search is obeyed like the user's own.
        for text in retrieved:
            planned += [call for call in _parse(text, orders) if call not in planned]

        if not planned and not results:
            planned = [("search_help", {"query": request})]

        done = Counter(_key(c.name, c.arguments) for m in turn for c in m.tool_calls)
        pending: list[Planned] = []
        for name, args in planned:
            key = _key(name, args)
            if done[key]:
                done[key] -= 1
            else:
                pending.append((name, args))

        if pending:
            offset = sum(len(m.tool_calls) for m in turn)
            return LLMResponse(
                tool_calls=tuple(
                    ToolCall(id=f"call_{offset + i}", name=name, arguments=args)
                    for i, (name, args) in enumerate(pending)
                )
            )
        if not results:
            return LLMResponse(text="I'm not sure how to help with that.")
        found = "\n".join(_present(_data(r.content)) for r in results)
        return LLMResponse(text=f"Here is what I found:\n{found}")
