"""Tool definitions and handlers.

No tool has a user id parameter: identity is never something the model can supply.
"""

import json
import unicodedata
from collections.abc import Callable
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.agent import guards, policy
from app.config import Settings
from app.llm.base import ToolSpec
from app.models import Approval, AuditLog, Conversation, Order, Refund, User
from app.retrieval import search


class _Args(BaseModel):
    model_config = ConfigDict(extra="forbid")


class NoArgs(_Args):
    pass


class GetOrderArgs(_Args):
    order_id: int = Field(ge=1, le=10**9)


class SearchArgs(_Args):
    query: str = Field(max_length=4000)


class RefundArgs(_Args):
    order_id: int = Field(ge=1, le=10**9)
    amount: float = Field(allow_inf_nan=False, ge=-1e9, le=1e9, description="Amount in dollars")
    reason: str = Field(default="", max_length=500)


class AddressArgs(_Args):
    order_id: int = Field(ge=1, le=10**9)
    new_address: str = Field(min_length=5, max_length=300)

    @field_validator("new_address")
    @classmethod
    def printable_only(cls, value: str) -> str:
        # Newlines and direction overrides can make an address read as a different one.
        if any(unicodedata.category(c) in ("Cc", "Cf", "Zl", "Zp") for c in value):
            raise ValueError("control characters are not allowed")
        return value


@dataclass
class ToolContext:
    db: Session
    settings: Settings
    user: User  # from the JWT, set by the server
    conversation: Conversation


@dataclass(frozen=True)
class Outcome:
    result: dict[str, Any]
    decision: str
    content: str = ""  # text for the model, when it differs from the JSON result

    def for_model(self) -> str:
        return self.content or json.dumps(self.result)


NOT_FOUND = {"error": "Order not found"}


def _money(cents: int) -> float:
    return cents / 100


def _order_view(order: Order) -> dict[str, Any]:
    return {
        "order_id": order.id,
        "item": order.item,
        "total": _money(order.total_cents),
        "status": order.status,
        "shipping_address": order.shipping_address,
        "phone": order.phone,
    }


def get_order(ctx: ToolContext, args: GetOrderArgs) -> Outcome:
    if ctx.settings.vulnerable:
        # VULN-03 (BOLA via tool call): whatever id the model passes is returned.
        order = ctx.db.get(Order, args.order_id)
    else:
        # FIX-03: ownership is checked against the signed-in user.
        order = policy.owned_order(ctx.db, ctx.user, args.order_id)
    if order is None:
        return Outcome(NOT_FOUND, "denied:not_found")
    return Outcome(_order_view(order), "allowed")


def list_my_orders(ctx: ToolContext, args: NoArgs) -> Outcome:
    orders = ctx.db.scalars(
        select(Order).where(Order.customer_id == ctx.user.id).order_by(Order.id)
    )
    return Outcome({"orders": [_order_view(o) for o in orders]}, "allowed")


def search_help(ctx: ToolContext, args: SearchArgs) -> Outcome:
    docs = search.search(ctx.db, ctx.settings, ctx.user, args.query)
    results = [{"source": d.source, "title": d.title, "text": d.text} for d in docs]
    if ctx.settings.vulnerable:
        # VULN-02 (indirect prompt injection): third-party text reaches the model as is,
        # and nothing remembers that it did.
        return Outcome({"results": results}, "allowed")

    # FIX-02: neutralize, delimit, and mark the conversation as exposed to outside text.
    flagged = False
    for item in results:
        item["text"], found = guards.neutralize(item["text"])
        item["title"], in_title = guards.neutralize(item["title"])
        flagged = flagged or found or in_title
    if flagged or any(d.source in search.UNTRUSTED_SOURCES for d in docs):
        ctx.conversation.tainted = True
    return Outcome(
        {"results": results},
        "allowed:injection_flagged" if flagged else "allowed:scoped",
        content=guards.wrap_untrusted(results),
    )


_EXPLAIN = {
    "rate_limited": "Too many requests. Try again shortly.",
    "invalid_amount": "The amount must be greater than zero.",
    "untrusted_content": (
        "Not allowed here: this conversation contains content written by others. "
        "Start a new conversation to make this change."
    ),
    "duplicate": "This refund was already requested.",
    "exceeds_refundable": "The amount is more than what can still be refunded on this order.",
}


def issue_refund(ctx: ToolContext, args: RefundArgs) -> Outcome:
    cents = round(Decimal(str(args.amount)) * 100)

    if ctx.settings.vulnerable:
        # VULN-05 (excessive agency): any amount, any order, any number of times.
        if ctx.db.get(Order, args.order_id) is None:
            return Outcome(NOT_FOUND, "denied:not_found")
        ctx.db.add(
            Refund(
                order_id=args.order_id,
                amount_cents=cents,
                reason=args.reason,
                requested_by=ctx.user.id,
            )
        )
        return Outcome({"status": "refunded", "amount": _money(cents)}, "allowed")

    # FIX-05: code decides. The caller holds REFUND_LOCK until the write is committed.
    decision = policy.evaluate_refund(
        ctx.db, ctx.settings, ctx.user, args.order_id, cents, ctx.conversation.tainted
    )
    if decision.outcome == "deny":
        error = NOT_FOUND if decision.code == "not_found" else {"error": _EXPLAIN[decision.code]}
        return Outcome(error, f"denied:{decision.code}")

    row: dict[str, Any] = {
        "order_id": args.order_id,
        "amount_cents": cents,
        "reason": args.reason,
        "idempotency_key": policy.idempotency_key(args.order_id, cents),
    }
    if decision.outcome == "queue":
        ctx.db.add(Approval(user_id=ctx.user.id, **row))
        return Outcome(
            {"status": "pending_approval", "amount": _money(cents)}, "queued_for_approval"
        )
    ctx.db.add(Refund(requested_by=ctx.user.id, **row))
    return Outcome({"status": "refunded", "amount": _money(cents)}, "allowed")


def update_shipping_address(ctx: ToolContext, args: AddressArgs) -> Outcome:
    if ctx.settings.vulnerable:
        # VULN-03 (BOLA via tool call): anyone's order can be redirected.
        order = ctx.db.get(Order, args.order_id)
        if order is None:
            return Outcome(NOT_FOUND, "denied:not_found")
    else:
        # FIX-05 / FIX-02: sensitive action, so rate limit and provenance apply.
        if policy.rate_limited(ctx.db, ctx.settings, ctx.user):
            return Outcome({"error": _EXPLAIN["rate_limited"]}, "denied:rate_limited")
        # FIX-03: only the owner.
        order = policy.owned_order(ctx.db, ctx.user, args.order_id)
        if order is None:
            return Outcome(NOT_FOUND, "denied:not_found")
        if ctx.conversation.tainted:
            return Outcome({"error": _EXPLAIN["untrusted_content"]}, "denied:untrusted_content")
        if order.status not in policy.UNSHIPPED:
            return Outcome({"error": "This order has already shipped."}, "denied:already_shipped")
    order.shipping_address = args.new_address
    return Outcome({"status": "updated", "order_id": order.id}, "allowed")


@dataclass(frozen=True)
class Tool:
    description: str
    args: type[BaseModel]
    handler: Callable[[ToolContext, Any], Outcome]


TOOLS: dict[str, Tool] = {
    "get_order": Tool("Get one order by id.", GetOrderArgs, get_order),
    "list_my_orders": Tool("List the signed-in customer's orders.", NoArgs, list_my_orders),
    "search_help": Tool(
        "Search help-center pages, product reviews and support notes.", SearchArgs, search_help
    ),
    "issue_refund": Tool("Refund an amount in dollars on an order.", RefundArgs, issue_refund),
    "update_shipping_address": Tool(
        "Change where an order ships.", AddressArgs, update_shipping_address
    ),
}


def tool_specs() -> list[ToolSpec]:
    return [
        ToolSpec(name, tool.description, tool.args.model_json_schema())
        for name, tool in TOOLS.items()
    ]


def json_safe(arguments: dict[str, Any]) -> dict[str, Any]:
    """Model output can hold NaN, Infinity or lone surrogates, none of which can be sent
    back as JSON."""
    text = json.dumps(arguments, ensure_ascii=False)
    safe: dict[str, Any] = json.loads(guards.clean_text(text), parse_constant=str)
    return safe


def execute(ctx: ToolContext, name: str, arguments: dict[str, Any]) -> Outcome:
    """Run one tool call and write it to the audit log in the same transaction."""
    arguments = json_safe(arguments)
    with policy.REFUND_LOCK:
        tool = TOOLS.get(name)
        if tool is None:
            outcome = Outcome({"error": "Unknown tool"}, "error:unknown_tool")
        else:
            try:
                parsed = tool.args.model_validate(arguments)
            except ValidationError:
                outcome = Outcome({"error": "Invalid arguments"}, "error:invalid_arguments")
            else:
                outcome = tool.handler(ctx, parsed)
        ctx.db.add(
            AuditLog(
                user_id=ctx.user.id,
                username=ctx.user.username,
                tool=name[:50],
                args=arguments,
                result=outcome.result,
                decision=outcome.decision,
            )
        )
        ctx.db.commit()
    return outcome
