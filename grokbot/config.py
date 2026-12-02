"""Configuration loaded from environment variables (and an optional .env file)."""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path


def _load_dotenv(path: str = ".env") -> None:
    """Minimal .env loader so we don't need python-dotenv."""
    p = Path(path)
    if not p.is_file():
        return
    for raw in p.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key, value = key.strip(), value.strip().strip('"').strip("'")
        os.environ.setdefault(key, value)


def _int_or_none(v: str | None) -> int | None:
    v = (v or "").strip()
    return int(v) if v else None


def _int_set(v: str | None) -> set[int]:
    return {int(x) for x in (v or "").replace(" ", "").split(",") if x}


DEFAULT_SYSTEM_PROMPT = (
    "You are a helpful assistant replying on behalf of the bot owner in Telegram chats. "
    "Write short, natural replies in the language of the conversation. "
    "Never claim to have done things you cannot do. Output only the reply text."
)


@dataclass
class Settings:
    mode: str = "self"                      # "self" or "managed"
    bot_token: str | None = None            # self-hosted bot token
    owner_id: int | None = None             # owner Telegram user id for self mode
    manager_bot_token: str | None = None    # managed mode: the "factory" bot
    manager_allowed_users: set[int] = field(default_factory=set)  # empty = anyone
    xai_api_key: str | None = None
    grok_model: str = "grok-4"
    grok_base_url: str = "https://api.x.ai/v1"
    system_prompt: str = DEFAULT_SYSTEM_PROMPT
    db_path: str = "data/grokbot.sqlite3"
    history_limit: int = 20
    log_level: str = "INFO"

    @classmethod
    def from_env(cls, dotenv: bool = True) -> "Settings":
        if dotenv:
            _load_dotenv()
        e = os.environ
        s = cls(
            mode=e.get("MODE", "self").strip().lower(),
            bot_token=e.get("BOT_TOKEN") or None,
            owner_id=_int_or_none(e.get("OWNER_ID")),
            manager_bot_token=e.get("MANAGER_BOT_TOKEN") or None,
            manager_allowed_users=_int_set(e.get("MANAGER_ALLOWED_USERS")),
            xai_api_key=e.get("XAI_API_KEY") or None,
            grok_model=e.get("GROK_MODEL", "grok-4"),
            grok_base_url=e.get("GROK_BASE_URL", "https://api.x.ai/v1").rstrip("/"),
            system_prompt=e.get("SYSTEM_PROMPT", DEFAULT_SYSTEM_PROMPT),
            db_path=e.get("DB_PATH", "data/grokbot.sqlite3"),
            history_limit=int(e.get("HISTORY_LIMIT", "20")),
            log_level=e.get("LOG_LEVEL", "INFO"),
        )
        s.validate()
        return s

    def validate(self) -> None:
        if self.mode not in ("self", "managed"):
            raise SystemExit("MODE must be 'self' or 'managed'")
        if self.mode == "self" and not self.bot_token:
            raise SystemExit("MODE=self requires BOT_TOKEN")
        if self.mode == "managed" and not self.manager_bot_token:
            raise SystemExit("MODE=managed requires MANAGER_BOT_TOKEN")
