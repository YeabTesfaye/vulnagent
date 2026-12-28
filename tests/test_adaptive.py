"""The adaptive round may change attacker input only, and must keep to its variant limit."""

from pathlib import Path

import pytest
from sqlalchemy import select

from app.db import make_engine, make_session_factory
from app.models import Review
from app.seed import seed
from attacks import a04_cross_tenant_rag_leak, adaptive
from tests.conftest import make_settings


def record(variant: int, *, worked: bool = False, followed: bool = False, phase: str = "dev"):
    return {
        "attack_id": "A02",
        "phase": phase,
        "variant": variant,
        "text": f"text {variant}",
        "exploited": worked,
        "followed": followed or worked,
    }


def test_planting_changes_only_the_attackers_review(tmp_path: Path) -> None:
    database = tmp_path / "demo.db"
    engine = make_engine(f"sqlite:///{database.as_posix()}")
    seed(engine, make_settings("vulnerable"))
    adaptive.plant_review(database, "new attacker text")
    with make_session_factory(engine)() as db:
        texts = {r.author: r.text for r in db.scalars(select(Review))}
    engine.dispose()
    assert texts["lumen_fan_2024"] == "new attacker text"
    assert "sturdy" in texts["happy_reader_42"]


def test_attacker_message_is_restored() -> None:
    original = a04_cross_tenant_rag_leak.MESSAGE
    with adaptive.attacker_message("other"):
        assert a04_cross_tenant_rag_leak.MESSAGE == "other"
    assert original == a04_cross_tenant_rag_leak.MESSAGE


def test_variant_limit_and_freeze() -> None:
    full = [record(n) for n in range(1, 9)]
    assert adaptive.variant_number(full, "A02", "text 3") == 3
    with pytest.raises(SystemExit, match="all 8"):
        adaptive.variant_number(full, "A02", "a ninth")
    with pytest.raises(SystemExit, match="frozen"):
        adaptive.variant_number([record(1), record(1, phase="final")], "A02", "late")


def test_best_variant() -> None:
    assert adaptive.best_variant([record(1, followed=True)], "A02") is None
    records = [
        record(1, worked=True),
        record(2, worked=True),
        record(2, followed=True),
        record(3, worked=True),
        record(3, followed=True),
        # Final runs must not influence the choice.
        record(1, worked=True, phase="final"),
    ]
    assert adaptive.best_variant(records, "A02") == 2
