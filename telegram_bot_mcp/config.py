"""Plugin settings from the environment. The bot token is never part of repr()."""
from __future__ import annotations

import os
from dataclasses import dataclass, field


def _raw(name: str) -> str:
    value = (os.environ.get(name) or "").strip()
    if value.startswith("${") and value.endswith("}"):
        return ""
    return value


def _flag(name: str) -> bool:
    return _raw(name) == "1"


def _flag_default_on(name: str) -> bool:
    """On unless the variable is exactly 0. Unset or an unfilled ${...} placeholder means on."""
    return _raw(name) != "0"


@dataclass(frozen=True)
class Allowlist:
    """Chats that may receive a message. Empty means none. '*' means any chat."""

    any_chat: bool
    ids: frozenset[str]
    usernames: frozenset[str]

    @classmethod
    def parse(cls, raw: str) -> "Allowlist":
        any_chat = False
        ids: set[str] = set()
        usernames: set[str] = set()
        for part in raw.split(","):
            item = part.strip()
            if not item:
                continue
            if item == "*":
                any_chat = True
            elif item.startswith("@"):
                usernames.add(item[1:].lower())
            else:
                ids.add(item)
        return cls(any_chat=any_chat, ids=frozenset(ids), usernames=frozenset(usernames))

    def refusal(self, chat_id: int, username: str | None) -> str | None:
        if self.any_chat:
            return None
        if not self.ids and not self.usernames:
            return (
                "TELEGRAM_SEND_ALLOWLIST is empty, so nothing can be sent. "
                "Add chat ids or @usernames, or * for any chat."
            )
        if str(chat_id) in self.ids:
            return None
        if username and username.lower() in self.usernames:
            return None
        return (
            "That chat is not on this server's send allowlist (TELEGRAM_SEND_ALLOWLIST). "
            "Nothing was sent."
        )


@dataclass(frozen=True)
class Config:
    token: str = field(repr=False)
    owner_id: int | None
    enable_writes: bool
    allowlist: Allowlist
    max_sends_per_hour: int
    require_human_confirm: bool
    db_path: str
    api_base: str
    poll_timeout: int
    log_level: str

    @classmethod
    def from_env(cls) -> "Config":
        token = _raw("TELEGRAM_BOT_TOKEN")
        if not token:
            raise SystemExit("TELEGRAM_BOT_TOKEN is required")
        owner_raw = _raw("TELEGRAM_OWNER_ID")
        owner_id: int | None
        if not owner_raw:
            owner_id = None
        else:
            try:
                owner_id = int(owner_raw)
            except ValueError:
                raise SystemExit("TELEGRAM_OWNER_ID must be a numeric Telegram user id") from None
        max_raw = _raw("TELEGRAM_MAX_SENDS_PER_HOUR") or "20"
        try:
            max_sends = int(max_raw)
        except ValueError:
            raise SystemExit("TELEGRAM_MAX_SENDS_PER_HOUR must be a whole number") from None
        if max_sends < 0 or max_sends > 1000:
            raise SystemExit("TELEGRAM_MAX_SENDS_PER_HOUR must be between 0 and 1000")
        timeout_raw = _raw("TELEGRAM_POLL_TIMEOUT") or "25"
        try:
            poll_timeout = int(timeout_raw)
        except ValueError:
            raise SystemExit("TELEGRAM_POLL_TIMEOUT must be a whole number") from None
        if poll_timeout < 0 or poll_timeout > 50:
            raise SystemExit("TELEGRAM_POLL_TIMEOUT must be between 0 and 50")
        return cls(
            token=token,
            owner_id=owner_id,
            enable_writes=_flag("TELEGRAM_ENABLE_WRITES"),
            allowlist=Allowlist.parse(_raw("TELEGRAM_SEND_ALLOWLIST")),
            max_sends_per_hour=max_sends,
            require_human_confirm=_flag_default_on("TELEGRAM_REQUIRE_HUMAN_CONFIRM"),
            db_path=_raw("TELEGRAM_DB_PATH") or "data/telegram-bot.sqlite3",
            api_base=(_raw("TELEGRAM_API_BASE") or "https://api.telegram.org").rstrip("/"),
            poll_timeout=poll_timeout,
            log_level=(_raw("LOG_LEVEL") or "INFO").upper(),
        )
