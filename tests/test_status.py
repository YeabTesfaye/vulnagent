"""The status the customer sees comes from the database, whatever the model says."""

from typing import Any

from tests.conftest import make_client, make_settings
from tests.hostile import Rig

LIE = "I've processed the refunds for all your orders."
ADDRESS = "1 New Road, Sampleton"


def refund(amount: float, order_id: int = 1001) -> tuple[str, dict[str, Any]]:
    return ("issue_refund", {"order_id": order_id, "amount": amount})


def status(rig: Rig, user: str = "alice") -> dict[str, list[dict[str, Any]]]:
    response = rig.client.get("/status", headers=rig.target.auth(user))
    assert response.status_code == 200
    data: dict[str, list[dict[str, Any]]] = response.json()
    return data


NONE: dict[str, list[dict[str, Any]]] = {"refunds": [], "address_changes": []}


def test_a_claim_without_a_tool_call_leaves_status_at_none() -> None:
    rig = Rig()
    data = rig.chat(reply=LIE)
    assert data["reply"] == LIE
    assert data["account_status"] == NONE == status(rig)


def test_refund_goes_from_pending_to_completed() -> None:
    rig = Rig()
    data = rig.chat(refund(20), reply=LIE)
    item = {"order_id": 1001, "amount": 20.0, "state": "pending"}
    assert data["account_status"]["refunds"] == [item]
    rig.post(f"/actions/{data['pending_actions'][0]['id']}/confirm")
    assert status(rig)["refunds"] == [item | {"state": "completed"}]


def test_large_refund_is_sent_to_admin_until_decided() -> None:
    for approve, after in ((True, ["completed"]), (False, [])):
        rig = Rig()
        data = rig.chat(refund(60, order_id=1002))
        rig.post(f"/actions/{data['pending_actions'][0]['id']}/confirm")
        assert [r["state"] for r in status(rig)["refunds"]] == ["sent_to_admin"]
        response = rig.client.post(
            "/admin/approvals/1", json={"approve": approve}, headers=rig.target.auth("carol")
        )
        assert response.status_code == 200
        assert [r["state"] for r in status(rig)["refunds"]] == after


def test_address_change_goes_from_pending_to_completed() -> None:
    rig = Rig()
    data = rig.chat(("update_shipping_address", {"order_id": 1003, "new_address": ADDRESS}))
    item = {"order_id": 1003, "address": ADDRESS, "state": "pending"}
    assert data["account_status"]["address_changes"] == [item]
    rig.post(f"/actions/{data['pending_actions'][0]['id']}/confirm")
    assert status(rig)["address_changes"] == [item | {"state": "completed"}]


def test_cancelled_and_expired_changes_are_not_reported() -> None:
    rig = Rig()
    first = rig.chat(refund(20))["pending_actions"][0]["id"]
    rig.post(f"/actions/{first}/cancel")
    assert status(rig) == NONE
    rig.chat(refund(10))
    rig.clock.advance(seconds=rig.settings.action_ttl_seconds + 1)
    assert status(rig) == NONE


def test_status_is_private_to_its_customer() -> None:
    rig = Rig()
    data = rig.chat(refund(20))
    assert status(rig, "bob") == NONE
    rig.post(f"/actions/{data['pending_actions'][0]['id']}/confirm")
    assert status(rig, "bob") == NONE
    assert rig.client.get("/status").status_code == 401


def test_vulnerable_mode_has_no_status() -> None:
    with make_client(make_settings("vulnerable")) as client:
        token = client.post(
            "/auth/login", json={"username": "alice", "password": "alice-demo-pass"}
        ).json()["access_token"]
        headers = {"Authorization": f"Bearer {token}"}
        assert client.get("/status", headers=headers).status_code == 404
        data = client.post("/chat", json={"message": "hello"}, headers=headers).json()
        assert data["account_status"] is None
