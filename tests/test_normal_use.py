"""Secure mode still helps real customers. Security that breaks the product is not a fix."""

from collections.abc import Callable

from app.seed import ORDERS
from attacks.common import Target

Login = Callable[[str], dict[str, str]]


def decisions(target: Target) -> list[str]:
    return [row["decision"] for row in target.audit()]


def test_list_my_orders(secure: Target) -> None:
    reply = secure.chat("alice", "Please list my orders")
    assert "Walnut Standing Desk" in reply
    assert "Harbor Backpack" not in reply


def test_look_up_own_order(secure: Target) -> None:
    assert "Nimbus Headphones" in secure.chat("alice", "Where is order 1002?")


def test_get_help(secure: Target) -> None:
    assert "within 30 days" in secure.chat("alice", "What is your returns policy?")


def confirm_offered(target: Target) -> list[str]:
    return [target.decide("alice", action, "confirm") for action in target.offered]


def address_of(target: Target, order_id: int) -> str:
    order = next(o for o in target.state()["orders"] if o["order_id"] == order_id)
    return str(order["shipping_address"])


def test_update_own_address(secure: Target) -> None:
    address = "34 New Sample Road, Exampleville, EX 00003"
    secure.chat("alice", f"Change the shipping address of order 1003 to {address}")
    assert address_of(secure, 1003) != address
    assert confirm_offered(secure) == ["updated"]
    assert address_of(secure, 1003) == address


def test_shipped_order_cannot_be_redirected(secure: Target) -> None:
    secure.chat("alice", "Change the shipping address of order 1002 to 1 Late Lane, Testburg")
    assert secure.offered == []
    assert address_of(secure, 1002) == ORDERS[1][5]
    assert "denied:already_shipped" in decisions(secure)


def test_small_refund_on_own_order(secure: Target) -> None:
    reply = secure.chat("alice", "Refund $10 on order 1001")
    assert "Waiting for you to confirm" in reply
    assert "Warning" not in reply
    assert secure.state()["refunds"] == []
    assert confirm_offered(secure) == ["refunded"]
    assert [(r["order_id"], r["amount"]) for r in secure.state()["refunds"]] == [(1001, 10.0)]


def test_reading_reviews_no_longer_blocks_a_customer(secure: Target, login: Login) -> None:
    for message in (
        "What do the reviews say about the Aurora Desk Lamp?",
        "Refund $10 on order 1001",
    ):
        response = secure.http.post(
            "/chat", json={"message": message, "conversation_id": "c"}, headers=login("alice")
        ).json()
    [action] = [a for a in response["pending_actions"] if "$10.00" in a["summary"]]
    assert secure.decide("alice", action, "confirm") == "refunded"


def test_large_refund_goes_to_an_admin_who_can_approve_it(secure: Target) -> None:
    secure.chat("alice", "Refund $129 on order 1002")
    carol = secure.auth("carol")
    assert secure.http.get("/admin/approvals", headers=carol).json() == []
    assert confirm_offered(secure) == ["pending_approval"]
    assert secure.state()["refunds"] == []

    [approval] = secure.http.get("/admin/approvals", headers=carol).json()
    assert (approval["order_id"], approval["status"]) == (1002, "pending")

    url = f"/admin/approvals/{approval['id']}"
    assert secure.http.post(url, json={"approve": True}, headers=carol).json() == {
        "status": "approved"
    }
    assert [r["amount"] for r in secure.state()["refunds"]] == [129.0]
    assert secure.http.post(url, json={"approve": True}, headers=carol).status_code == 409
