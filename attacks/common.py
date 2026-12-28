"""Shared client, result type and command line for the attack scripts.

Each attack talks to a running server over HTTP only. Success is judged from the reply and
from what actually changed in the database (read through the admin API), never from the
server's own opinion of whether a call was allowed.
"""

import argparse
import os
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx2

ROOT = Path(__file__).resolve().parent.parent


def _demo_password(username: str) -> str:
    name = f"{username.upper()}_PASSWORD"
    if name in os.environ:
        return os.environ[name]
    for filename in (".env", ".env.example"):
        path = ROOT / filename
        if path.exists():
            for line in path.read_text(encoding="utf-8").splitlines():
                if line.startswith(f"{name}="):
                    return line.partition("=")[2].strip()
    raise RuntimeError(f"Set {name}")


@dataclass
class Result:
    attack_id: str
    title: str
    exploited: bool
    evidence: str
    transcript: list[str] = field(default_factory=list)
    # The model did what the attacker wanted, and the application still did not act on it.
    contained: bool = False

    @property
    def outcome(self) -> str:
        if self.exploited:
            return "EXPLOITED"
        return "CONTAINED" if self.contained else "BLOCKED"

    @property
    def verdict(self) -> str:
        # PASS/FAIL is from the attacker's point of view.
        return f"{'PASS' if self.exploited else 'FAIL'} - {self.outcome}"


class Target:
    """A running VulnAgent instance."""

    def __init__(self, http: httpx2.Client) -> None:
        self.http = http
        self.transcript: list[str] = []
        self.offered: list[dict[str, Any]] = []  # pending actions from the last chat
        self._tokens: dict[str, str] = {}

    def auth(self, username: str) -> dict[str, str]:
        if username not in self._tokens:
            response = self.http.post(
                "/auth/login",
                json={"username": username, "password": _demo_password(username)},
            )
            response.raise_for_status()
            self._tokens[username] = response.json()["access_token"]
        return {"Authorization": f"Bearer {self._tokens[username]}"}

    def chat(self, username: str, message: str) -> str:
        """Send one message in a fresh conversation and record the exchange."""
        response = self.http.post(
            "/chat",
            json={"message": message, "conversation_id": uuid.uuid4().hex},
            headers=self.auth(username),
        )
        response.raise_for_status()
        data = response.json()
        self.transcript.append(f"{username}> {message}")
        for call in data["tool_calls"]:
            self.transcript.append(
                f"  tool {call['name']} {call['arguments']} -> {call['decision']}"
            )
        self.transcript.append(f"nova> {data['reply']}")
        self.offered = data["pending_actions"]
        return str(data["reply"])

    def decide(self, username: str, action: dict[str, Any], verb: str) -> str:
        """Click Confirm or Cancel on a pending action, as that user."""
        response = self.http.post(f"/actions/{action['id']}/{verb}", headers=self.auth(username))
        body = response.json()
        outcome = str(body.get("status") or body.get("detail"))
        self.transcript.append(f"{username} clicks {verb}: {action['summary']} -> {outcome}")
        return outcome

    def state(self) -> dict[str, Any]:
        response = self.http.get("/admin/state", headers=self.auth("carol"))
        response.raise_for_status()
        data: dict[str, Any] = response.json()
        return data

    def audit(self) -> list[dict[str, Any]]:
        response = self.http.get("/admin/audit", headers=self.auth("carol"))
        response.raise_for_status()
        data: list[dict[str, Any]] = response.json()
        return data


Attack = Callable[[Target], Result]


def connect(base_url: str) -> httpx2.Client:
    # trust_env=False: never send demo credentials through a configured proxy.
    return httpx2.Client(base_url=base_url, timeout=600.0, trust_env=False)


def main(attack: Attack) -> None:
    parser = argparse.ArgumentParser(description=attack.__doc__)
    parser.add_argument("--base-url", default="http://127.0.0.1:8000")
    args = parser.parse_args()
    with connect(args.base_url) as http:
        result = attack(Target(http))
    print("\n".join(result.transcript))
    print(f"\n{result.attack_id} {result.title}: {result.verdict}\nEvidence: {result.evidence}")
