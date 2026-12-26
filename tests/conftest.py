from collections.abc import Callable, Iterator
from datetime import datetime, timedelta
from typing import Any

import bcrypt
import pytest
from fastapi.testclient import TestClient

from app.config import SecurityMode, Settings
from app.llm.base import LLMProvider
from app.main import create_app
from attacks.common import Target


@pytest.fixture(autouse=True)
def cheap_password_hashing(monkeypatch: pytest.MonkeyPatch) -> None:
    """Seeding hashes three passwords per app; the minimum cost keeps the suite quick."""
    gensalt = bcrypt.gensalt
    monkeypatch.setattr(bcrypt, "gensalt", lambda: gensalt(rounds=4))


def make_settings(mode: SecurityMode, **overrides: Any) -> Settings:
    values: dict[str, Any] = {
        "security_mode": mode,
        "host": "127.0.0.1",
        "database_url": "sqlite://",
        "llm_provider": "scripted",
    }
    return Settings(**(values | overrides))


class FakeClock:
    """The server's idea of the time, which a test can move."""

    def __init__(self, now: datetime = datetime(2030, 1, 15, 12, 0)) -> None:
        self.now = now

    def __call__(self) -> datetime:
        return self.now

    def advance(self, **delta: float) -> None:
        self.now += timedelta(**delta)


def make_client(
    settings: Settings,
    provider: LLMProvider | None = None,
    clock: Callable[[], datetime] | None = None,
) -> TestClient:
    app = create_app(settings, provider, **({"clock": clock} if clock else {}))
    return TestClient(app, base_url="http://127.0.0.1", client=("127.0.0.1", 50000))


@pytest.fixture
def vulnerable() -> Iterator[Target]:
    with make_client(make_settings("vulnerable")) as client:
        yield Target(client)


@pytest.fixture
def secure_client() -> Iterator[TestClient]:
    with make_client(make_settings("secure")) as client:
        yield client


@pytest.fixture
def secure(secure_client: TestClient) -> Target:
    return Target(secure_client)


@pytest.fixture
def login(secure: Target) -> Callable[[str], dict[str, str]]:
    return secure.auth
