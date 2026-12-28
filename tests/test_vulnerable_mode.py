"""Every exploit SUCCEEDS in vulnerable mode, and vulnerable mode stays local."""

import pytest
from fastapi.testclient import TestClient

from app.main import StartupError, check_startup, create_app
from attacks.common import Attack, Target
from attacks.run_all import ATTACKS
from tests.conftest import make_settings


@pytest.mark.parametrize("attack", ATTACKS, ids=lambda a: a.__module__.split(".")[-1])
def test_exploit_succeeds(vulnerable: Target, attack: Attack) -> None:
    result = attack(vulnerable)
    assert result.outcome == "EXPLOITED", result.evidence


@pytest.mark.parametrize("host", ["0.0.0.0", "::", "192.0.2.10", "localhost"])
def test_refuses_to_start_on_other_hosts(host: str) -> None:
    with pytest.raises(StartupError, match="Refusing to start"):
        create_app(make_settings("vulnerable", host=host))


@pytest.mark.parametrize("argv", [["uvicorn", "--host", "0.0.0.0"], ["uvicorn", "--host=0.0.0.0"]])
def test_refuses_uvicorn_host_flag(monkeypatch: pytest.MonkeyPatch, argv: list[str]) -> None:
    monkeypatch.setattr("sys.argv", argv)
    with pytest.raises(StartupError):
        check_startup(make_settings("vulnerable"))


def test_secure_mode_may_bind_elsewhere() -> None:
    check_startup(make_settings("secure", host="0.0.0.0"))


@pytest.mark.parametrize(
    ("client_ip", "base_url"),
    [("192.0.2.10", "http://127.0.0.1"), ("127.0.0.1", "http://rebound.example.com")],
)
def test_rejects_remote_clients_and_foreign_host_headers(client_ip: str, base_url: str) -> None:
    app = create_app(make_settings("vulnerable"))
    with TestClient(app, base_url=base_url, client=(client_ip, 1234)) as client:
        assert client.get("/health").status_code == 403
