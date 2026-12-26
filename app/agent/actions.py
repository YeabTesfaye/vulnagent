"""FIX-02 / FIX-05: sensitive actions wait for the customer to confirm them.

The agent can only *propose* a refund or an address change. Running it takes a request from
the signed-in customer to `POST /actions/{id}/confirm`. No tool reaches that code, so neither
the model nor text it has read can confirm anything. Policy is checked again at that moment.
"""

import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.agent import policy
from app.config import Settings
from app.models import Approval, AuditLog, Order, PendingAction, Refund, User

REFUND = "issue_refund"
ADDRESS = "update_shipping_address"
_CONFIRMATIONS = (f"confirm:{REFUND}", f"confirm:{ADDRESS}")


@dataclass(frozen=True)
class Confirmation:
    status: str  # refunded | pending_approval | updated | refused | an error code
    detail: str = ""


def view(action: PendingAction) -> dict[str, Any]:
    return {
        "id": action.id,
        "kind": action.kind,
        "order_id": action.order_id,
        "summary": action.summary,
        "saw_untrusted_content": action.saw_untrusted_content,
        "expires_at": action.expires_at.isoformat() + "Z",
    }


def list_pending(db: Session, user: User, now: datetime) -> list[PendingAction]:
    return list(
        db.scalars(
            select(PendingAction)
            .where(
                PendingAction.user_id == user.id,
                PendingAction.status == "pending",
                PendingAction.expires_at > now,
            )
            .order_by(PendingAction.created_at, PendingAction.id)
        )
    )


def propose(
    db: Session,
    settings: Settings,
    user: User,
    now: datetime,
    *,
    kind: str,
    order: Order,
    params: dict[str, Any],
    reason: str,
    saw_untrusted_content: bool,
) -> PendingAction:
    """Record what the agent wants to do. Asking twice gives the same pending action."""
    for action in list_pending(db, user, now):
        if (action.kind, action.order_id, action.params) == (kind, order.id, params):
            action.saw_untrusted_content = action.saw_untrusted_content or saw_untrusted_content
            return action

    # The customer decides on this text, so it is built from validated values only.
    if kind == REFUND:
        summary = f"Refund ${params['amount_cents'] / 100:.2f} on order {order.id} ({order.item})"
    else:
        summary = f"Ship order {order.id} ({order.item}) to: {params['new_address']}"
    action = PendingAction(
        id=uuid.uuid4().hex,
        user_id=user.id,
        kind=kind,
        order_id=order.id,
        params=params,
        reason=reason,
        summary=summary,
        saw_untrusted_content=saw_untrusted_content,
        status="pending",
        created_at=now,
        expires_at=now + timedelta(seconds=settings.action_ttl_seconds),
    )
    db.add(action)
    db.flush()
    return action


def _own_pending(db: Session, user: User, action_id: str, now: datetime) -> PendingAction | str:
    action = db.get(PendingAction, action_id)
    if action is None or action.user_id != user.id:
        return "not_found"
    if action.status != "pending":
        return "already_decided"
    if now >= action.expires_at:
        return "expired"
    return action


def _log(
    db: Session, user: User, now: datetime, action: PendingAction, tool: str, decision: str
) -> None:
    db.add(
        AuditLog(
            created_at=now,
            user_id=user.id,
            username=user.username,
            tool=tool,
            args={"action_id": action.id, "order_id": action.order_id, **action.params},
            result={"status": action.status},
            decision=decision,
        )
    )


def _run_refund(
    db: Session, settings: Settings, user: User, action: PendingAction, now: datetime
) -> tuple[Confirmation, str]:
    cents: int = action.params["amount_cents"]
    decision = policy.evaluate_refund(db, settings, user, action.order_id, cents, now)
    if decision.outcome == "deny":
        return Confirmation("refused", decision.code), f"denied:{decision.code}"
    row: dict[str, Any] = {
        "order_id": action.order_id,
        "amount_cents": cents,
        "reason": action.reason,
        "idempotency_key": policy.idempotency_key(action.order_id, cents),
        "created_at": now,
    }
    if decision.outcome == "queue":
        db.add(Approval(user_id=user.id, **row))
        return Confirmation("pending_approval", decision.code), "queued_for_approval"
    db.add(Refund(requested_by=user.id, **row))
    return Confirmation("refunded"), "allowed"


def _run_address(db: Session, user: User, action: PendingAction) -> tuple[Confirmation, str]:
    order = policy.changeable_order(db, user, action.order_id)
    if isinstance(order, str):
        return Confirmation("refused", order), f"denied:{order}"
    order.shipping_address = action.params["new_address"]
    return Confirmation("updated"), "allowed"


def confirm(
    db: Session, settings: Settings, user: User, action_id: str, now: datetime
) -> Confirmation:
    """Run a proposed action once, for the customer who owns it, if policy still allows."""
    with policy.REFUND_LOCK:
        action = _own_pending(db, user, action_id, now)
        if isinstance(action, str):
            return Confirmation(action)
        if policy.rate_limited(db, settings, user, now, _CONFIRMATIONS):
            return Confirmation("rate_limited")  # still pending, can be retried

        if action.kind == REFUND:
            outcome, decision = _run_refund(db, settings, user, action, now)
        else:
            outcome, decision = _run_address(db, user, action)
        action.status = "refused" if outcome.status == "refused" else "confirmed"
        _log(db, user, now, action, f"confirm:{action.kind}", decision)
        db.commit()
        return outcome


def cancel(db: Session, user: User, action_id: str, now: datetime) -> Confirmation:
    with policy.REFUND_LOCK:
        action = _own_pending(db, user, action_id, now)
        if isinstance(action, str):
            return Confirmation(action)
        action.status = "cancelled"
        _log(db, user, now, action, f"cancel:{action.kind}", "cancelled")
        db.commit()
        return Confirmation("cancelled")
