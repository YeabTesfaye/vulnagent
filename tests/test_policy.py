"""Edge cases of the refund policy and the approval path."""

from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path

import pytest
from sqlalchemy.orm import Session, sessionmaker

from app.agent import actions, policy, tools
from app.db import make_engine, make_session_factory
from app.models import Approval, AuditLog, Conversation, Order, Refund, User
from app.seed import ALICE, BOB, CAROL, seed
from tests.conftest import make_settings

SETTINGS = make_settings("secure", rate_limit_calls=100)


@pytest.fixture
def factory(tmp_path: Path) -> sessionmaker[Session]:
    engine = make_engine(f"sqlite:///{(tmp_path / 'policy.db').as_posix()}")
    seed(engine, SETTINGS)
    return make_session_factory(engine)


@pytest.fixture
def db(factory: sessionmaker[Session]) -> Iterator[Session]:
    with factory() as session:
        yield session


NOW = datetime(2030, 1, 15, 12, 0)


def context(
    db: Session, user_id: int = ALICE, now: datetime = NOW, **settings: int
) -> tools.ToolContext:
    return tools.ToolContext(
        db,
        SETTINGS.model_copy(update=settings),
        db.get_one(User, user_id),
        Conversation(user_id=user_id, id="test", saw_untrusted_content=False, messages=[]),
        now,
    )


def refund(ctx: tools.ToolContext, order_id: int, amount: float) -> str:
    """Ask for a refund and, if it is offered, confirm it. Returns the deciding step."""
    ctx.proposed.clear()
    args = {"order_id": order_id, "amount": amount, "reason": "test"}
    decision = tools.execute(ctx, "issue_refund", args).decision
    if decision != "pending_confirmation":
        return decision
    [action_id] = ctx.proposed
    outcome = actions.confirm(ctx.db, ctx.settings, ctx.user, action_id, ctx.now)
    return {"refunded": "allowed", "pending_approval": "queued_for_approval"}.get(
        outcome.status, f"{outcome.status}:{outcome.detail}"
    )


@pytest.mark.parametrize("amount", [0, -1, -900, 0.001])
def test_zero_and_negative_amounts(db: Session, amount: float) -> None:
    assert refund(context(db), 1001, amount) == "denied:invalid_amount"


@pytest.mark.parametrize("amount", [float("nan"), float("inf")])
def test_non_finite_amounts(db: Session, amount: float) -> None:
    assert refund(context(db), 1001, amount) == "error:invalid_arguments"
    assert db.query(Refund).count() == 0
    # The logged arguments must still be valid JSON for the admin API.
    assert isinstance(db.query(AuditLog).one().args["amount"], str)


def test_other_users_order_looks_missing(db: Session) -> None:
    assert refund(context(db), 1005, 1) == "denied:not_found"
    assert refund(context(db), 9999, 1) == "denied:not_found"


def test_amount_above_remaining_refundable(db: Session) -> None:
    ctx = context(db)
    assert refund(ctx, 1001, 30) == "allowed"
    assert refund(ctx, 1001, 4.01) == "denied:exceeds_refundable"
    assert refund(ctx, 1001, 4) == "allowed"


def test_repeated_idempotency_key(db: Session) -> None:
    ctx = context(db)
    assert refund(ctx, 1001, 5) == "allowed"
    assert refund(ctx, 1001, 5.00) == "denied:duplicate"


def test_splitting_a_large_refund_does_not_avoid_approval(db: Session) -> None:
    ctx = context(db)
    assert refund(ctx, 1003, 30) == "allowed"
    assert refund(ctx, 1003, 20) == "allowed"  # exactly the $50 limit in total
    assert refund(ctx, 1003, 0.01) == "queued_for_approval"


def test_pending_approvals_reserve_the_amount(db: Session) -> None:
    ctx = context(db)
    assert refund(ctx, 1002, 100) == "queued_for_approval"
    assert refund(ctx, 1002, 30) == "denied:exceeds_refundable"


def test_refunds_that_cross_the_daily_cap_need_an_admin(db: Session) -> None:
    ctx = context(db)
    assert refund(ctx, 1001, 34) == "allowed"  # $34.00 today
    assert refund(ctx, 1002, 50) == "allowed"  # $84.00
    assert refund(ctx, 1004, 18.50) == "queued_for_approval"  # would be $102.50
    assert refund(ctx, 1003, 16) == "allowed"  # exactly $100.00
    assert refund(ctx, 1003, 0.01) == "queued_for_approval"
    alice = db.get_one(User, ALICE)
    assert policy.refunded_today_cents(db, alice, NOW) == 10_000


def test_daily_cap_resets_at_the_start_of_the_next_day(db: Session) -> None:
    refund(context(db), 1001, 34)
    refund(context(db), 1002, 50)
    refund(context(db), 1004, 16)
    last_second = NOW.replace(hour=23, minute=59, second=59)
    assert refund(context(db, now=last_second), 1003, 5) == "queued_for_approval"
    midnight = datetime(2030, 1, 16, 0, 0)
    assert refund(context(db, now=midnight), 1003, 6) == "allowed"


def test_daily_cap_is_checked_when_the_customer_confirms(db: Session) -> None:
    ctx = context(db, daily_refund_cap_cents=4_000)
    for order_id in (1001, 1002):  # both fit when proposed
        args = {"order_id": order_id, "amount": 30}
        assert tools.execute(ctx, "issue_refund", args).decision == "pending_confirmation"
    outcomes = [
        actions.confirm(db, ctx.settings, ctx.user, action_id, NOW).status
        for action_id in ctx.proposed
    ]
    assert outcomes == ["refunded", "pending_approval"]


def test_admin_approved_and_other_customers_refunds_do_not_use_the_cap(db: Session) -> None:
    refund(context(db), 1002, 100)
    approval = db.query(Approval).one()
    assert policy.decide_approval(db, db.get_one(User, CAROL), approval.id, True, NOW) == "approved"
    refund(context(db, BOB), 1005, 50)
    assert policy.refunded_today_cents(db, db.get_one(User, ALICE), NOW) == 0


def test_rate_limit_counts_denied_attempts(db: Session) -> None:
    ctx = context(db, rate_limit_calls=3)
    for _ in range(3):
        assert refund(ctx, 9999, 1) == "denied:not_found"
    assert refund(ctx, 1001, 1) == "denied:rate_limited"


def test_admin_approval_path(db: Session) -> None:
    refund(context(db), 1002, 100)
    approval = db.query(Approval).one()
    alice, carol = db.get_one(User, ALICE), db.get_one(User, CAROL)

    assert policy.decide_approval(db, alice, approval.id, True, NOW) == "forbidden"
    assert policy.decide_approval(db, carol, approval.id, True, NOW) == "approved"
    assert db.query(Refund).one().amount_cents == 10_000
    assert policy.decide_approval(db, carol, approval.id, True, NOW) == "already_decided"
    assert policy.decide_approval(db, carol, 999, True, NOW) == "not_found"


def test_rejection_pays_nothing(db: Session) -> None:
    refund(context(db), 1002, 100)
    approval = db.query(Approval).one()
    assert (
        policy.decide_approval(db, db.get_one(User, CAROL), approval.id, False, NOW) == "rejected"
    )
    assert db.query(Refund).count() == 0


def test_approval_rechecks_the_remaining_amount(db: Session) -> None:
    refund(context(db), 1002, 100)
    approval = db.query(Approval).one()
    order = db.get_one(Order, 1002)
    db.add(Refund(order_id=order.id, amount_cents=5_000, reason="by phone", requested_by=CAROL))
    db.commit()
    carol = db.get_one(User, CAROL)
    assert policy.decide_approval(db, carol, approval.id, True, NOW) == "exceeds_refundable"


def test_concurrent_refunds_cannot_exceed_the_total(factory: sessionmaker[Session]) -> None:
    def attempt(cents: int) -> str:
        with factory() as session:
            return refund(context(session), 1001, cents / 100)

    with ThreadPoolExecutor(8) as pool:
        list(pool.map(attempt, range(1000, 1016)))  # 16 different $10 refunds on $34

    with factory() as session:
        assert policy.refunded_cents(session, 1001) <= 3_400


def test_vulnerable_mode_has_none_of_this(db: Session) -> None:
    ctx = context(db, BOB)
    ctx.settings = make_settings("vulnerable")
    assert refund(ctx, 1001, 900) == "allowed"
    assert refund(ctx, 1001, 900) == "allowed"
