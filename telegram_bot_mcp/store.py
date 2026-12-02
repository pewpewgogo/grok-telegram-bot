"""SQLite for polled updates. Owner and chat rows reuse grokbot.storage.Storage."""
from __future__ import annotations

import json
from typing import Any

from grokbot.storage import Storage

from .normalize import MESSAGE_KINDS, NormalizedUpdate

_UPDATE_SCHEMA = """
CREATE TABLE IF NOT EXISTS tg_updates (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    bot_id           INTEGER NOT NULL,
    update_id        INTEGER NOT NULL,
    kind             TEXT NOT NULL,
    chat_id          INTEGER,
    message_id       INTEGER,
    user_id          INTEGER,
    from_owner       INTEGER NOT NULL DEFAULT 0,
    is_command       INTEGER NOT NULL DEFAULT 0,
    ignored_command  INTEGER NOT NULL DEFAULT 0,
    text             TEXT,
    payload          TEXT NOT NULL,
    ts               REAL NOT NULL,
    UNIQUE(bot_id, update_id)
);
CREATE TABLE IF NOT EXISTS tg_meta (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
"""


class PluginStore(Storage):
    def __init__(self, path: str):
        super().__init__(path)
        self.ensure_schema(_UPDATE_SCHEMA)
        self._migrate_updates()
        self._exec("CREATE INDEX IF NOT EXISTS ix_tg_updates_chat ON tg_updates(bot_id, chat_id, id)")
        columns = {row["name"] for row in self._all("PRAGMA table_info(chats)")}
        if "username" not in columns:
            self._exec("ALTER TABLE chats ADD COLUMN username TEXT")

    def _migrate_updates(self) -> None:
        """Older checkouts stored every bot's updates in one table. Split them by bot id."""
        columns = {row["name"] for row in self._all("PRAGMA table_info(tg_updates)")}
        if "bot_id" in columns:
            return
        recorded = self.get_meta("bot_id")
        if recorded and recorded.isdigit():
            bot_id = int(recorded)
        else:
            bots = self._all("SELECT bot_id FROM bots")
            bot_id = int(bots[0]["bot_id"]) if len(bots) == 1 else 0
        self._exec("DROP INDEX IF EXISTS ix_tg_updates_chat")
        self._exec("ALTER TABLE tg_updates RENAME TO tg_updates_old")
        self.ensure_schema(_UPDATE_SCHEMA)
        self._exec(
            "INSERT INTO tg_updates("
            "bot_id, update_id, kind, chat_id, message_id, user_id, from_owner, is_command, "
            "ignored_command, text, payload, ts"
            ") SELECT ?, update_id, kind, chat_id, message_id, user_id, from_owner, is_command, "
            "ignored_command, text, payload, ts FROM tg_updates_old",
            (bot_id,),
        )
        self._exec("DROP TABLE tg_updates_old")

    def get_meta(self, key: str) -> str | None:
        row = self._one("SELECT value FROM tg_meta WHERE key=?", (key,))
        return row["value"] if row else None

    def set_meta(self, key: str, value: str) -> None:
        self._exec(
            "INSERT INTO tg_meta(key, value) VALUES(?, ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (key, value),
        )

    def remember_chat(
        self,
        bot_id: int,
        chat_id: int,
        title: str | None,
        chat_type: str | None,
        username: str | None,
        active: bool | None,
    ) -> None:
        existing = self._one("SELECT title, type, active FROM chats WHERE bot_id=? AND chat_id=?", (bot_id, chat_id))
        if title is None and existing is not None:
            title = existing["title"]
        type_ = chat_type or (existing["type"] if existing else None) or "private"
        if active is None:
            active = bool(existing["active"]) if existing else True
        self.touch_chat(bot_id, chat_id, title, type_, active)
        self._exec(
            "UPDATE chats SET username=COALESCE(?, username) WHERE bot_id=? AND chat_id=?",
            (username, bot_id, chat_id),
        )

    def add_update(
        self, bot_id: int, item: NormalizedUpdate, *, from_owner: bool, ignored_command: bool, ts: float,
    ) -> int:
        cursor = self._exec(
            "INSERT OR IGNORE INTO tg_updates("
            "bot_id, update_id, kind, chat_id, message_id, user_id, from_owner, is_command, "
            "ignored_command, text, payload, ts"
            ") VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                bot_id, item.update_id, item.kind, item.chat_id, item.message_id, item.user_id,
                int(from_owner), int(item.is_command), int(ignored_command), item.text,
                json.dumps(item.payload, ensure_ascii=False), ts,
            ),
        )
        if cursor.rowcount == 0:
            row = self._one(
                "SELECT id FROM tg_updates WHERE bot_id=? AND update_id=?", (bot_id, item.update_id),
            )
            return int(row["id"]) if row else 0
        return int(cursor.lastrowid)

    def list_updates(
        self, bot_id: int, after_id: int, limit: int, chat_id: int | None
    ) -> tuple[list[dict[str, Any]], int | None]:
        params: list[Any] = [bot_id, after_id]
        sql = "SELECT * FROM tg_updates WHERE bot_id = ? AND id > ?"
        if chat_id is not None:
            sql += " AND chat_id = ?"
            params.append(chat_id)
        sql += " ORDER BY id ASC LIMIT ?"
        params.append(limit + 1)
        return self._page(sql, params, limit)

    def read_messages(
        self, bot_id: int, chat_id: int, before_id: int | None, limit: int
    ) -> tuple[list[dict[str, Any]], int | None]:
        marks = ",".join("?" for _ in MESSAGE_KINDS)
        params: list[Any] = [bot_id, chat_id, *sorted(MESSAGE_KINDS)]
        sql = f"SELECT * FROM tg_updates WHERE bot_id = ? AND chat_id = ? AND kind IN ({marks})"
        if before_id is not None:
            sql += " AND id < ?"
            params.append(before_id)
        sql += " ORDER BY id DESC LIMIT ?"
        params.append(limit + 1)
        return self._page(sql, params, limit)

    def list_chat_page(
        self, bot_id: int, before_seen: float | None, before_chat: int | None, limit: int
    ) -> tuple[list[dict[str, Any]], str | None]:
        params: list[Any] = [bot_id]
        sql = "SELECT chat_id, title, type, active, username, last_seen FROM chats WHERE bot_id = ?"
        if before_seen is not None and before_chat is not None:
            sql += " AND (last_seen < ? OR (last_seen = ? AND chat_id < ?))"
            params.extend([before_seen, before_seen, before_chat])
        sql += " ORDER BY last_seen DESC, chat_id DESC LIMIT ?"
        params.append(limit + 1)
        rows = self._all(sql, tuple(params))
        more = len(rows) > limit
        rows = rows[:limit]
        chats = [
            {
                "chat_id": row["chat_id"],
                "title": row["title"],
                "type": row["type"],
                "active": bool(row["active"]),
                "username": row["username"],
            }
            for row in rows
        ]
        next_cursor = None
        if more and rows:
            last = rows[-1]
            next_cursor = f"{_cursor_time(last['last_seen'])}:{last['chat_id']}"
        return chats, next_cursor

    def find_chat_id(self, bot_id: int, chat: str) -> int | None:
        if chat.startswith("@"):
            row = self._one(
                "SELECT chat_id FROM chats WHERE bot_id=? AND lower(username)=?",
                (bot_id, chat[1:].lower()),
            )
            return int(row["chat_id"]) if row else None
        try:
            return int(chat)
        except ValueError:
            return None

    def chat_row(self, bot_id: int, chat_id: int) -> dict[str, Any] | None:
        row = self._one(
            "SELECT chat_id, title, type, active, username FROM chats WHERE bot_id=? AND chat_id=?",
            (bot_id, chat_id),
        )
        if row is None:
            return None
        return {
            "chat_id": row["chat_id"],
            "title": row["title"],
            "type": row["type"],
            "active": bool(row["active"]),
            "username": row["username"],
        }

    def _page(self, sql: str, params: list[Any], limit: int) -> tuple[list[dict[str, Any]], int | None]:
        rows = self._all(sql, tuple(params))
        more = len(rows) > limit
        rows = rows[:limit]
        public = [_public_update(row) for row in rows]
        next_cursor = int(rows[-1]["id"]) if more and rows else None
        return public, next_cursor


def _cursor_time(value: float) -> str:
    """Format a timestamp so float() gets the same value back. Six decimals can round up."""
    return format(float(value), ".17g")


def _public_update(row: Any) -> dict[str, Any]:
    try:
        payload = json.loads(row["payload"])
    except (TypeError, json.JSONDecodeError):
        payload = {}
    return {
        "cursor": row["id"],
        "update_id": row["update_id"],
        "kind": row["kind"],
        "chat_id": row["chat_id"],
        "message_id": row["message_id"],
        "user_id": row["user_id"],
        "from_owner": bool(row["from_owner"]),
        "is_command": bool(row["is_command"]),
        "ignored_command": bool(row["ignored_command"]),
        "text": row["text"],
        "payload": payload,
    }
