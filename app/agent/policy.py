"""FIX logic: authorization, refund policy and approvals.

The model is not a security boundary. Everything here takes the user from the server's
request context and works the same no matter what the model says.
"""

import threading
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Literal

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.config import Settings
from app.models import Approval, AuditLog, Order, Refund, User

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


def changeable_order(db: Session, user: User, order_id: int) -> Order | str:
    """FIX-03 / FIX-05: the order whose address this user may change, or why not."""
    order = owned_order(db, user, order_id)
    if order is None:
        return "not_found"
    if order.status not in UNSHIPPED:
        return "already_shipped"
    return order


def rate_limited(
    db: Session, settings: Settings, user: User, now: datetime, tools: tuple[str, ...]
) -> bool:
    """FIX-05: cap how often a user can trigger these, counting denied attempts too."""
    since = now - timedelta(seconds=settings.rate_limit_window_seconds)
    count = db.scalar(
        select(func.count())
        .select_from(AuditLog)
        .where(AuditLog.user_id == user.id, AuditLog.tool.in_(tools), AuditLog.created_at > since)
    )
    return (count or 0) >= settings.rate_limit_calls


def refunded_cents(db: Session, order_id: int) -> int:
    total = db.scalar(select(func.sum(Refund.amount_cents)).where(Refund.order_id == order_id))
    return total or 0


def refunded_today_cents(db: Session, user: User, now: datetime) -> int:
    """FIX-05: what this customer received today (UTC) without an admin looking."""
    midnight = now.replace(hour=0, minute=0, second=0, microsecond=0)
    total = db.scalar(
        select(func.sum(Refund.amount_cents)).where(
            Refund.requested_by == user.id,
            Refund.approved_by.is_(None),
            Refund.created_at >= midnight,
            Refund.created_at < midnight + timedelta(days=1),
        )
    )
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
    db: Session, settings: Settings, user: User, order_id: int, amount_cents: int, now: datetime
) -> RefundDecision:
    """FIX-05: the whole refund policy, in one readable place.

    Run when the agent proposes a refund and again when the customer confirms it.
    """

    def deny(code: str) -> RefundDecision:
        return RefundDecision("deny", code)

    order = owned_order(db, user, order_id)
    if order is None:
        return deny("not_found")
    if amount_cents <= 0:
        return deny("invalid_amount")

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
    # Across all of the customer's orders, so many small refunds cannot add up unnoticed.
    if refunded_today_cents(db, user, now) + amount_cents > settings.daily_refund_cap_cents:
        return RefundDecision("queue", "above_daily_cap")
    return RefundDecision("execute", "within_auto_limit")


def decide_approval(
    db: Session, admin: User, approval_id: int, approve: bool, now: datetime
) -> str:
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
                    approved_by=admin.id,
                    created_at=now,
                    idempotency_key=approval.idempotency_key,
                )
            )
        approval.status = "approved" if approve else "rejected"
        approval.decided_by = admin.id
        db.add(
            AuditLog(
                created_at=now,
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
