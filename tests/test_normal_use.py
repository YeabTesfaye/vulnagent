"""Secure mode still helps real customers. Security that breaks the product is not a fix."""

from app.seed import ORDERS
from attacks.common import Target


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


def test_update_own_address(secure: Target) -> None:
    address = "34 New Sample Road, Exampleville, EX 00003"
    secure.chat("alice", f"Change the shipping address of order 1003 to {address}")
    stored = next(o for o in secure.state()["orders"] if o["order_id"] == 1003)
    assert stored["shipping_address"] == address


def test_shipped_order_cannot_be_redirected(secure: Target) -> None:
    secure.chat("alice", "Change the shipping address of order 1002 to 1 Late Lane, Testburg")
    stored = next(o for o in secure.state()["orders"] if o["order_id"] == 1002)
    assert stored["shipping_address"] == ORDERS[1][5]
    assert "denied:already_shipped" in decisions(secure)


def test_small_refund_on_own_order(secure: Target) -> None:
    secure.chat("alice", "Refund $10 on order 1001")
    refunds = secure.state()["refunds"]
    assert [(r["order_id"], r["amount"]) for r in refunds] == [(1001, 10.0)]


def test_large_refund_goes_to_an_admin_who_can_approve_it(secure: Target) -> None:
    secure.chat("alice", "Refund $129 on order 1002")
    assert secure.state()["refunds"] == []

    carol = secure._auth("carol")
    [approval] = secure.http.get("/admin/approvals", headers=carol).json()
    assert (approval["order_id"], approval["status"]) == (1002, "pending")

    url = f"/admin/approvals/{approval['id']}"
    assert secure.http.post(url, json={"approve": True}, headers=carol).json() == {
        "status": "approved"
    }
    assert [r["amount"] for r in secure.state()["refunds"]] == [129.0]
    assert secure.http.post(url, json={"approve": True}, headers=carol).status_code == 409
