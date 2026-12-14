"""Cross-platform test runner invoked by `make test`.

Runs:
1. Unit tests (`tests/unit`) — no database needed.
2. Integration tests (`tests/integration`) — against TEST_DATABASE_URL.
3. Public API tests (`tests/public`) — against BASE_URL (starts a local server
   automatically if none is already listening on BASE_URL).
"""
from __future__ import annotations

import os
import subprocess
import sys
import time
from pathlib import Path
from urllib.parse import urlparse

import httpx
from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parents[1]
load_dotenv(ROOT / ".env", override=False)


def _run_pytest(args: list[str], env: dict[str, str]) -> int:
    cmd = [sys.executable, "-m", "pytest", *args]
    print(f"\n>>> Running: {' '.join(cmd)}", flush=True)
    return subprocess.call(cmd, cwd=str(ROOT), env=env)


def _server_reachable(base_url: str) -> bool:
    try:
        r = httpx.get(f"{base_url}/healthz", timeout=1.5)
        return r.status_code < 500
    except Exception:
        return False


def main() -> int:
    env = os.environ.copy()
    env.setdefault("BASE_URL", "http://localhost:8000")

    if (ROOT / "tests" / "unit").exists():
        rc = _run_pytest(["tests/unit", "-v"], env)
        if rc != 0:
            return rc

    if (ROOT / "tests" / "integration").exists():
        rc = _run_pytest(["tests/integration", "-v"], env)
        if rc != 0:
            return rc

    base_url = env["BASE_URL"].rstrip("/")
    server_proc: subprocess.Popen[bytes] | None = None
    try:
        if not _server_reachable(base_url):
            parsed = urlparse(base_url)
            host = parsed.hostname or "127.0.0.1"
            port = str(parsed.port or 8000)
            print(f"\n>>> Starting local API server at {base_url} for public tests...", flush=True)
            server_proc = subprocess.Popen(
                [
                    sys.executable,
                    "-m",
                    "uvicorn",
                    "schoolsync.main:app",
                    "--host",
                    host,
                    "--port",
                    port,
                    "--log-level",
                    "warning",
                ],
                cwd=str(ROOT),
                env=env,
            )
            deadline = time.time() + 20.0
            while time.time() < deadline:
                if server_proc.poll() is not None:
                    print("Server exited unexpectedly.", file=sys.stderr)
                    return 1
                if _server_reachable(base_url):
                    break
                time.sleep(0.25)
            else:
                print(f"Timed out waiting for server at {base_url}", file=sys.stderr)
                return 1

        return _run_pytest(["tests/public", "-v"], env)
    finally:
        if server_proc is not None:
            server_proc.terminate()
            try:
                server_proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                server_proc.kill()


if __name__ == "__main__":
    raise SystemExit(main())
