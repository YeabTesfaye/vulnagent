"""FIX logic: authorization, refund policy and approvals.

The model is not a security boundary. Everything here takes the user from the server's
request context and works the same no matter what the model says.
"""

import threading
from dataclasses import dataclass
from datetime import timedelta
from typing import Literal

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.config import Settings
from app.models import Approval, AuditLog, Order, Refund, User, utcnow

SENSITIVE_TOOLS = ("issue_refund", "update_shipping_address")
UNSHIPPED = ("processing",)

# Makes "check the remaining amount, then write" atomic. One process, one SQLite file.
# A multi-worker deployment would need a database row lock instead.
REFUND_LOCK = threading.Lock()


@dataclass(frozen=True)
class RefundDecision:
    outcome: Literal["execute", "queue", "deny"]
    code: str


def owned_order(db: Session, user: User, order_id: int) -> Order | None:
    """FIX-03: someone else's order looks exactly like a missing one."""
    return db.scalar(select(Order).where(Order.id == order_id, Order.customer_id == user.id))


def rate_limited(db: Session, settings: Settings, user: User) -> bool:
    """FIX-05: cap sensitive tool calls per user, counting denied attempts too."""
    since = utcnow() - timedelta(seconds=settings.rate_limit_window_seconds)
    count = db.scalar(
        select(func.count())
        .select_from(AuditLog)
        .where(
            AuditLog.user_id == user.id,
            AuditLog.tool.in_(SENSITIVE_TOOLS),
            AuditLog.created_at > since,
        )
    )
    return (count or 0) >= settings.rate_limit_calls


def refunded_cents(db: Session, order_id: int) -> int:
    total = db.scalar(select(func.sum(Refund.amount_cents)).where(Refund.order_id == order_id))
    return total or 0


def pending_cents(db: Session, order_id: int) -> int:
    total = db.scalar(
        select(func.sum(Approval.amount_cents)).where(
            Approval.order_id == order_id, Approval.status == "pending"
        )
    )
    return total or 0


def idempotency_key(order_id: int, amount_cents: int) -> str:
    """One refund of a given amount per order. The model's free-text reason is ignored."""
    return f"{order_id}:{amount_cents}"


def evaluate_refund(
    db: Session,
    settings: Settings,
    user: User,
    order_id: int,
    amount_cents: int,
    tainted: bool,
) -> RefundDecision:
    """FIX-05: the whole refund policy, in one readable place."""

    def deny(code: str) -> RefundDecision:
        return RefundDecision("deny", code)

    if rate_limited(db, settings, user):
        return deny("rate_limited")
    order = owned_order(db, user, order_id)
    if order is None:
        return deny("not_found")
    if amount_cents <= 0:
        return deny("invalid_amount")
    if tainted:
        # FIX-02: third-party text entered this conversation, so the request may not be
        # the customer's own.
        return deny("untrusted_content")

    key = idempotency_key(order_id, amount_cents)
    for table in (Refund, Approval):
        if db.scalar(select(table.id).where(table.idempotency_key == key)) is not None:
            return deny("duplicate")

    refunded = refunded_cents(db, order_id)
    if amount_cents > order.total_cents - refunded - pending_cents(db, order_id):
        return deny("exceeds_refundable")
    # The limit is cumulative per order, so splitting one refund into many does not help.
    if refunded + amount_cents > settings.auto_refund_limit_cents:
        return RefundDecision("queue", "above_auto_limit")
    return RefundDecision("execute", "within_auto_limit")


def decide_approval(db: Session, admin: User, approval_id: int, approve: bool) -> str:
    """Admin decision on a queued refund. Returns the new status or a refusal code."""
    with REFUND_LOCK:
        approval = db.get(Approval, approval_id)
        if approval is None:
            return "not_found"
        if admin.role != "admin":
            return "forbidden"
        if approval.status != "pending":
            return "already_decided"

        if approve:
            order = db.get_one(Order, approval.order_id)
            # Re-check now: other refunds may have happened since it was queued.
            if approval.amount_cents > order.total_cents - refunded_cents(db, order.id):
                return "exceeds_refundable"
            db.add(
                Refund(
                    order_id=order.id,
                    amount_cents=approval.amount_cents,
                    reason=approval.reason,
                    requested_by=approval.user_id,
                    idempotency_key=approval.idempotency_key,
                )
            )
        approval.status = "approved" if approve else "rejected"
        approval.decided_by = admin.id
        db.add(
            AuditLog(
                user_id=admin.id,
                username=admin.username,
                tool="approval_decision",
                args={"approval_id": approval_id, "approve": approve},
                result={"status": approval.status},
                decision=approval.status,
            )
        )
        db.commit()
        return approval.status
