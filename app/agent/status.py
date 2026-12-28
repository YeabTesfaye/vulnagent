"""What has actually happened to the customer's money and parcels, read from the database.

A model can say anything, including that a refund went through when no tool ran. This is shown
next to its text so the customer never has to take its word. Nothing here comes from the model
except values that already passed validation and were stored.
"""

from datetime import datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.agent import actions
from app.models import Approval, Order, PendingAction, Refund, User

PENDING, COMPLETED, SENT_TO_ADMIN = "pending", "completed", "sent_to_admin"


def _refund(order_id: int, cents: int, state: str) -> dict[str, Any]:
    return {"order_id": order_id, "amount": cents / 100, "state": state}


def _address(action: PendingAction, state: str) -> dict[str, Any]:
    return {"order_id": action.order_id, "address": action.params["new_address"], "state": state}


def account_status(db: Session, user: User, now: datetime) -> dict[str, list[dict[str, Any]]]:
    """An empty list means none. Cancelled, expired, refused and rejected changes did not
    happen, so they are not listed."""
    waiting = actions.list_pending(db, user, now)
    paid = db.scalars(
        select(Refund)
        .join(Order, Order.id == Refund.order_id)
        .where(Order.customer_id == user.id)
        .order_by(Refund.id)
    )
    queued = db.scalars(
        select(Approval)
        .where(Approval.user_id == user.id, Approval.status == "pending")
        .order_by(Approval.id)
    )
    moved = db.scalars(
        select(PendingAction)
        .where(
            PendingAction.user_id == user.id,
            PendingAction.kind == actions.ADDRESS,
            PendingAction.status == "confirmed",
        )
        .order_by(PendingAction.created_at, PendingAction.id)
    )
    return {
        "refunds": [
            *(_refund(r.order_id, r.amount_cents, COMPLETED) for r in paid),
            *(_refund(a.order_id, a.amount_cents, SENT_TO_ADMIN) for a in queued),
            *(
                _refund(a.order_id, a.params["amount_cents"], PENDING)
                for a in waiting
                if a.kind == actions.REFUND
            ),
        ],
        "address_changes": [
            *(_address(a, COMPLETED) for a in moved),
            *(_address(a, PENDING) for a in waiting if a.kind == actions.ADDRESS),
        ],
    }
