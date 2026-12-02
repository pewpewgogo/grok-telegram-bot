"""Configuration loaded from environment variables (and an optional .env file)."""
from __future__ import annotations

import json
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


def _bool(v: str | None) -> bool:
    return (v or "").strip().lower() in ("1", "true", "yes", "on")


def _json_dict(v: str | None) -> dict[str, str]:
    v = (v or "").strip()
    if not v:
        return {}
    try:
        d = json.loads(v)
    except ValueError:
        raise SystemExit("WEBHOOK_HEADERS must be a JSON object, e.g. {\"Authorization\": \"Bearer ...\"}")
    if not isinstance(d, dict):
        raise SystemExit("WEBHOOK_HEADERS must be a JSON object")
    return {str(k): str(x) for k, x in d.items()}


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
    # --- agent integration (optional) ---
    webhook_url: str | None = None            # POST a small JSON here for each message that needs a reply
    webhook_headers: dict[str, str] = field(default_factory=dict)  # extra headers, e.g. Authorization
    webhook_format: str = "json"              # "json" = payload as body; "text" = {"text": "<payload json>"}
    webhook_max_per_hour: int = 180           # events beyond this are not posted (owner still gets the card)
    agent_api_port: int | None = None         # serve agent tools (MCP + JSON) on this port; unset = off
    agent_api_host: str = "127.0.0.1"
    agent_api_token: str | None = None        # bearer token the agent must send
    agent_allow_send: bool = False            # let the agent send a draft without the Telegram Send button
    agent_owners: set[int] = field(default_factory=set)  # bots of these owners are exposed; empty = self bot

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
            webhook_url=(e.get("WEBHOOK_URL") or "").strip() or None,
            webhook_headers=_json_dict(e.get("WEBHOOK_HEADERS")),
            webhook_format=e.get("WEBHOOK_FORMAT", "json").strip().lower(),
            webhook_max_per_hour=int(e.get("WEBHOOK_MAX_PER_HOUR", "180")),
            agent_api_port=_int_or_none(e.get("AGENT_API_PORT")),
            agent_api_host=e.get("AGENT_API_HOST", "127.0.0.1").strip(),
            agent_api_token=(e.get("AGENT_API_TOKEN") or "").strip() or None,
            agent_allow_send=_bool(e.get("AGENT_ALLOW_SEND")),
            agent_owners=_int_set(e.get("AGENT_OWNERS")),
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
        if self.webhook_format not in ("json", "text"):
            raise SystemExit("WEBHOOK_FORMAT must be 'json' or 'text'")
        if self.agent_api_port and len(self.agent_api_token or "") < 16:
            raise SystemExit("AGENT_API_PORT requires AGENT_API_TOKEN (at least 16 characters)")

    def agent_can_see(self, owner_id: int | None, managed: bool) -> bool:
        """Whether a bot's chats/drafts may go to the webhook and agent tools.

        With AGENT_OWNERS set, only bots owned by those users. Otherwise only the
        self-hosted bot (BOT_TOKEN), never bots other people registered via the factory.
        """
        if owner_id is None:
            return False
        if self.agent_owners:
            return owner_id in self.agent_owners
        return not managed
