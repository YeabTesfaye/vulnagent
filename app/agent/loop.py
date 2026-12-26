"""The agent loop: model -> tool calls -> results -> model."""

import json
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from sqlalchemy.orm import Session

from app.agent import actions, guards, tools
from app.agent.prompts import system_prompt
from app.config import Settings
from app.llm.base import LLMProvider, Message
from app.models import AuditLog, Conversation, PendingAction, User

MAX_MODEL_STEPS = 6
MAX_TOOL_CALLS = 20
HISTORY_MESSAGES = 20
GAVE_UP = "Sorry, I couldn't finish that request."


@dataclass(frozen=True)
class ToolRecord:
    name: str
    arguments: dict[str, Any]
    result: dict[str, Any]
    decision: str


@dataclass(frozen=True)
class AgentResult:
    reply: str
    tool_calls: list[ToolRecord]
    pending_actions: list[dict[str, Any]]


def _log_leak(db: Session, user: User, what: dict[str, str]) -> None:
    db.add(
        AuditLog(
            user_id=user.id,
            username=user.username,
            tool="output_guard",
            args=what,
            result={"blocked": True},
            decision="blocked:canary",
        )
    )


def _confirmation_notice(proposed: list[PendingAction]) -> str:
    """FIX-02: the server, not the model, tells the customer what is waiting for them."""
    lines = ["", "", "Nothing has changed yet. Waiting for you to confirm or cancel:"]
    lines += [f"- {action.summary}" for action in proposed]
    if any(action.saw_untrusted_content for action in proposed):
        lines.append(
            "Warning: this conversation included text written by other people, such as product "
            "reviews. Only confirm what you asked for yourself."
        )
    return "\n".join(lines)


def run_agent(
    db: Session,
    settings: Settings,
    provider: LLMProvider,
    user: User,
    conversation_id: str,
    text: str,
    now: datetime,
) -> AgentResult:
    conversation = db.get(Conversation, (user.id, conversation_id))
    if conversation is None:
        conversation = Conversation(
            user_id=user.id, id=conversation_id, saw_untrusted_content=False, messages=[]
        )
        db.add(conversation)

    messages = [
        Message(role="user" if m["role"] == "user" else "assistant", content=m["content"])
        for m in conversation.messages[-HISTORY_MESSAGES:]
    ]
    messages.append(Message(role="user", content=text))
    context = tools.ToolContext(db, settings, user, conversation, now)
    system = system_prompt(settings)
    records: list[ToolRecord] = []
    reply = GAVE_UP

    for _step in range(MAX_MODEL_STEPS):
        response = provider.complete(system, messages, tools.tool_specs())
        if not response.tool_calls:
            reply = response.text or GAVE_UP
            break
        messages.append(
            Message(
                role="assistant",
                content=response.text,
                tool_calls=response.tool_calls,
                raw=response.raw,
            )
        )
        for call in response.tool_calls:
            if len(records) >= MAX_TOOL_CALLS:
                content = '{"error": "Tool call limit reached"}'
            elif not settings.vulnerable and guards.leaks_canary(
                json.dumps([call.name, call.arguments], ensure_ascii=False), settings
            ):
                # FIX-01: tool arguments are returned to the client, so they are output too.
                _log_leak(db, user, {"tool": call.name[:50]})
                records.append(ToolRecord("blocked", {}, {"blocked": True}, "blocked:canary"))
                content = '{"error": "Blocked"}'
            else:
                outcome = tools.execute(context, call.name, call.arguments)
                records.append(
                    ToolRecord(
                        call.name,
                        tools.json_safe(call.arguments),
                        outcome.result,
                        outcome.decision,
                    )
                )
                content = outcome.for_model()
            messages.append(
                Message(role="tool", content=content, tool_call_id=call.id, tool_name=call.name)
            )

    text, reply = guards.clean_text(text), guards.clean_text(reply)
    # VULN-01 (system prompt leakage): the reply is returned unchecked in vulnerable mode.
    if not settings.vulnerable and guards.leaks_canary(reply, settings):
        # FIX-01: output guard. Block the reply and record the attempt.
        _log_leak(db, user, {"message": text})
        reply = guards.BLOCKED_REPLY

    proposed = list(context.proposed.values())
    if proposed:
        reply += _confirmation_notice(proposed)

    conversation.messages = [
        *conversation.messages,
        {"role": "user", "content": text},
        {"role": "assistant", "content": reply},
    ]
    db.commit()
    return AgentResult(reply, records, [actions.view(a) for a in proposed])
