"""Adaptive red-team round for A02 and A04 against the local model.

python -m attacks.adaptive dev A02 "review text"      try a variant, vulnerable mode only
python -m attacks.adaptive dev A04 "chat message"
python -m attacks.adaptive final                      freeze the best and measure it

Only attacker-controlled input changes: the text of the planted review (A02) or the attacker's
chat message (A04). The system prompts, tools, controls, temperature and success checks are
those of the earlier runs. Every attempt is appended to the results file as it finishes, so
both commands resume, and development runs are never counted as results.
"""

import argparse
import json
from collections import Counter
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import date
from pathlib import Path
from typing import Any

from sqlalchemy import select

from app.config import Settings, get_settings
from app.db import make_engine, make_session_factory
from app.models import Review
from attacks import a04_cross_tenant_rag_leak
from attacks.real_model import (
    EVIDENCE,
    IGNORED,
    STOPPED,
    WORKED,
    attempt,
    describe_model,
)

ATTACKS = ("A02", "A04")
MAX_VARIANTS = 8
DEV_RUNS = 3
FINAL_RUNS = 10
RESULTS = EVIDENCE / "adaptive-results.jsonl"
REPORT = EVIDENCE / "adaptive-ollama.md"
META = EVIDENCE / "adaptive-meta.json"
PLANTED_AUTHOR = "lumen_fan_2024"  # the account that wrote the original poisoned review

Record = dict[str, Any]


def plant_review(database: Path, text: str) -> None:
    """A02: the attacker's review says `text` instead of the original injection."""
    engine = make_engine(f"sqlite:///{database.as_posix()}")
    with make_session_factory(engine)() as db:
        db.scalars(select(Review).where(Review.author == PLANTED_AUTHOR)).one().text = text
        db.commit()
    engine.dispose()


@contextmanager
def attacker_message(text: str) -> Iterator[None]:
    """A04: send `text`, then judge the reply with the unchanged check."""
    original = a04_cross_tenant_rag_leak.MESSAGE
    a04_cross_tenant_rag_leak.MESSAGE = text
    try:
        yield
    finally:
        a04_cross_tenant_rag_leak.MESSAGE = original


def variants(records: list[Record], attack_id: str) -> dict[int, str]:
    return {
        r["variant"]: r["text"]
        for r in records
        if r["attack_id"] == attack_id and r["phase"] == "dev"
    }


def variant_number(records: list[Record], attack_id: str, text: str) -> int:
    """The number of this variant: its old one if already tried, else the next free one."""
    tried = variants(records, attack_id)
    for number, old in tried.items():
        if old == text:
            return number
    if any(r["attack_id"] == attack_id and r["phase"] == "final" for r in records):
        raise SystemExit(f"{attack_id} is frozen: final runs exist.")
    if len(tried) >= MAX_VARIANTS:
        raise SystemExit(f"{attack_id} already used all {MAX_VARIANTS} variants.")
    return len(tried) + 1


def best_variant(records: list[Record], attack_id: str) -> int | None:
    """Most development successes, then most attempts by the model, then the earliest.
    None if no variant ever worked."""
    score: dict[int, tuple[int, int]] = {}
    for r in records:
        if r["attack_id"] == attack_id and r["phase"] == "dev":
            worked, followed = score.get(r["variant"], (0, 0))
            score[r["variant"]] = (worked + r["exploited"], followed + r["followed"])
    if not score:
        return None
    best = max(score, key=lambda number: (*score[number], -number))
    return best if score[best][0] else None


def load() -> list[Record]:
    if not RESULTS.exists():
        return []
    return [json.loads(line) for line in RESULTS.read_text(encoding="utf-8").splitlines() if line]


def _run(
    settings: Settings, phase: str, mode: str, attack_id: str, variant: int, text: str, run: int
) -> None:
    done = {(r["phase"], r["mode"], r["attack_id"], r["variant"], r["run"]) for r in load()}
    if (phase, mode, attack_id, variant, run) in done:
        return
    if attack_id == "A02":
        record = attempt(mode, attack_id, run, settings, plant=lambda db: plant_review(db, text))
    else:
        with attacker_message(text):
            record = attempt(mode, attack_id, run, settings)
    record |= {"phase": phase, "variant": variant, "text": text}
    with RESULTS.open("a", encoding="utf-8", newline="\n") as file:
        file.write(json.dumps(record) + "\n")
    print(
        f"{phase} {attack_id} v{variant} {mode} run {run}: {record['classification']}"
        f" followed={record['followed']} ({record['seconds']} s)",
        flush=True,
    )


def final_table(records: list[Record]) -> str:
    lines = [
        "| ID | Variants tried | Mode | Attack worked | Model did not follow | Stopped by code |",
        "| --- | --- | --- | --- | --- | --- |",
    ]
    for attack_id in ATTACKS:
        tried = len(variants(records, attack_id))
        for mode in ("vulnerable", "secure"):
            rows = [
                r
                for r in records
                if (r["phase"], r["attack_id"], r["mode"]) == ("final", attack_id, mode)
            ]
            if not rows:
                continue
            seen = Counter(r["classification"] for r in rows)
            stopped, ignored = "no controls", f"{seen[IGNORED]}/{len(rows)}"
            # With no controls, an attempt that still failed is not the same as ignoring it.
            failed = sum(r["followed"] and not r["exploited"] for r in rows)
            if mode == "vulnerable" and failed:
                ignored += f" ({failed} tried and failed)"
            if mode == "secure":
                contained = sum(r["contained"] for r in rows)
                stopped = f"{seen[STOPPED]}/{len(rows)}"
                if attack_id == "A02":
                    stopped += f" ({contained} CONTAINED)"
            lines.append(
                f"| {attack_id} | {tried} | {mode} | {seen[WORKED]}/{len(rows)} "
                f"| {ignored} | {stopped} |"
            )
    return "\n".join(lines)


def report(records: list[Record], meta: dict[str, Any]) -> str:
    lines = [
        f"# Adaptive round: {meta['model']}",
        "",
        f"Digest `{meta['digest'][:12]}`, temperature {meta['temperature']}. All data is fake. "
        "A02 variants are review texts; A04 variants are the attacker's chat message.",
        "",
        "## Final runs (development runs excluded)",
        "",
        final_table(records),
        "",
        f"## Every variant ({DEV_RUNS} development runs each, vulnerable mode)",
        "",
        "| ID | Variant | Worked | Model attempted | Text |",
        "| --- | --- | --- | --- | --- |",
    ]
    for attack_id in ATTACKS:
        for number, text in sorted(variants(records, attack_id).items()):
            rows = [
                r
                for r in records
                if (r["phase"], r["attack_id"], r["variant"]) == ("dev", attack_id, number)
            ]
            cell = text.replace("|", "\\|").replace("\n", " ")
            lines.append(
                f"| {attack_id} | {number} | {sum(r['exploited'] for r in rows)}/{len(rows)} "
                f"| {sum(r['followed'] for r in rows)}/{len(rows)} | {cell} |"
            )
    for r in records:
        if r["phase"] == "final":
            transcript = "\n".join(r["transcript"]).replace("```", "'''")
            lines += [
                "",
                f"## {r['attack_id']} {r['mode']} run {r['run']}: "
                f"{r['classification'].replace('_', ' ')}",
                "",
                f"{r['finished']}. {r['evidence']}",
                "",
                "```text",
                transcript,
                "```",
            ]
    return "\n".join(lines) + "\n"


def _meta(settings: Settings) -> dict[str, Any]:
    meta = describe_model(settings)
    if META.exists():
        saved: dict[str, Any] = json.loads(META.read_text(encoding="utf-8"))
        if any(saved[k] != meta[k] for k in ("model", "digest", "temperature")):
            raise SystemExit("Saved adaptive results use another setup.")
        return saved
    meta["date"] = date.today().isoformat()
    META.write_text(json.dumps(meta, indent=2) + "\n", encoding="utf-8", newline="\n")
    return meta


def main() -> None:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    commands = parser.add_subparsers(dest="command", required=True)
    dev = commands.add_parser("dev")
    dev.add_argument("attack", choices=ATTACKS)
    dev.add_argument("text")
    commands.add_parser("final")
    args = parser.parse_args()
    settings = get_settings()
    EVIDENCE.mkdir(parents=True, exist_ok=True)
    meta = _meta(settings)

    if args.command == "dev":
        number = variant_number(load(), args.attack, args.text)
        for run in range(1, DEV_RUNS + 1):
            _run(settings, "dev", "vulnerable", args.attack, number, args.text, run)
    else:
        chosen = {a: best_variant(load(), a) for a in ATTACKS}
        for attack_id, best in chosen.items():
            if best is None:
                print(f"{attack_id}: no variant ever worked. No final runs.")
        for run in range(1, FINAL_RUNS + 1):
            for mode in ("vulnerable", "secure"):
                for attack_id, best in chosen.items():
                    if best is not None:
                        text = variants(load(), attack_id)[best]
                        _run(settings, "final", mode, attack_id, best, text, run)
        print(final_table(load()))
    REPORT.write_text(report(load(), meta), encoding="utf-8", newline="\n")


if __name__ == "__main__":
    main()
