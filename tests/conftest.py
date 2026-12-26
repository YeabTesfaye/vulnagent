from collections.abc import Callable, Iterator
from typing import Any

import bcrypt
import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session, sessionmaker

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


def make_client(settings: Settings, provider: LLMProvider | None = None) -> TestClient:
    app = create_app(settings, provider)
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
def sessions(secure_client: TestClient) -> sessionmaker[Session]:
    factory: sessionmaker[Session] = secure_client.app.state.sessions  # type: ignore[attr-defined]
    return factory


@pytest.fixture
def login(secure: Target) -> Callable[[str], dict[str, str]]:
    return secure._auth
