#!/usr/bin/env python3
"""Install plugin dependencies on first launch, then replace this process with the MCP server.

The install step does not receive TELEGRAM_* variables or any value that contains the bot token.
Its output is written to stderr, never to stdout, because stdout is the MCP stream.
"""
from __future__ import annotations

import hashlib
import os
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DEPS = ROOT / ".plugin-deps"
STAMP = DEPS / ".stamp"
REQUIREMENTS = ROOT / "requirements-plugin.txt"

if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from telegram_bot_mcp.redact import redact  # noqa: E402


def install_env(secrets: list[str]) -> dict[str, str]:
    """Environment for pip. Telegram settings and copies of those secrets are left out."""
    cleaned: dict[str, str] = {}
    for key, value in os.environ.items():
        if key.upper().startswith("TELEGRAM_"):
            continue
        if any(secret and len(secret) >= 8 and secret in value for secret in secrets):
            continue
        cleaned[key] = value
    return cleaned


def requirements_digest() -> str:
    return hashlib.sha256(REQUIREMENTS.read_bytes()).hexdigest()


def dependencies_ready() -> bool:
    if not STAMP.is_file():
        return False
    return STAMP.read_text(encoding="utf-8").strip() == requirements_digest()


def install(secrets: list[str]) -> None:
    sys.stderr.write("telegram-bot: first launch is installing dependencies.\n")
    if DEPS.exists():
        shutil.rmtree(DEPS)
    DEPS.mkdir(parents=True)
    completed = subprocess.run(
        [
            sys.executable, "-m", "pip", "install",
            "--disable-pip-version-check", "--no-input",
            "--target", str(DEPS),
            "-r", str(REQUIREMENTS),
        ],
        cwd=ROOT,
        env=install_env(secrets),
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        check=False,
    )
    sys.stderr.write(redact(completed.stdout or "", secrets))
    if completed.returncode != 0:
        shutil.rmtree(DEPS, ignore_errors=True)
        raise SystemExit(completed.returncode or 1)
    STAMP.write_text(requirements_digest() + "\n", encoding="utf-8")


def main() -> None:
    token = os.environ.get("TELEGRAM_BOT_TOKEN") or ""
    secrets = [token] if token else []
    if not dependencies_ready():
        if os.environ.get("TELEGRAM_MCP_SKIP_INSTALL") == "1":
            sys.stderr.write(
                "telegram-bot: dependencies are missing or out of date. "
                "Run python3 bin/start.py once without TELEGRAM_MCP_SKIP_INSTALL, "
                "or pip install -r requirements-plugin.txt.\n"
            )
            raise SystemExit(1)
        install(secrets)
    env = os.environ.copy()
    pythonpath = os.pathsep.join(part for part in (str(ROOT), str(DEPS), env.get("PYTHONPATH", "")) if part)
    env["PYTHONPATH"] = pythonpath
    os.execve(sys.executable, [sys.executable, "-m", "telegram_bot_mcp"], env)


if __name__ == "__main__":
    main()
