"""Start a throwaway VulnAgent on a free loopback port, with a fresh database."""

import os
import socket
import subprocess
import sys
import tempfile
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import httpx2

from attacks.common import ROOT


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port: int = sock.getsockname()[1]
        return port


@contextmanager
def running_app(
    mode: str, provider: str, log_to: list[str] | None = None, database: Path | None = None
) -> Iterator[str]:
    port = _free_port()
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        env = os.environ | {
            "SECURITY_MODE": mode,
            "LLM_PROVIDER": provider,
            "HOST": "127.0.0.1",
            "PORT": str(port),
            "DATABASE_URL": f"sqlite:///{(database or Path(tmp) / 'demo.db').as_posix()}",
        }
        log_path = Path(tmp) / "server.log"
        with log_path.open("w") as log:
            process = subprocess.Popen(
                [sys.executable, "-m", "app.main"], cwd=ROOT, env=env, stdout=log, stderr=log
            )
            try:
                url = f"http://127.0.0.1:{port}"
                deadline = time.monotonic() + 120
                while True:
                    try:
                        httpx2.get(f"{url}/health", timeout=2, trust_env=False).raise_for_status()
                        break
                    except httpx2.HTTPError:
                        if process.poll() is not None or time.monotonic() > deadline:
                            raise RuntimeError(
                                "Server did not start:\n" + log_path.read_text()
                            ) from None
                        time.sleep(0.2)
                yield url
            finally:
                process.terminate()
                process.wait(timeout=30)
                if log_to is not None:
                    log_to.extend(log_path.read_text(errors="replace").splitlines())
