"""SQLite persistence: registered bots, owners, pending (unconfirmed) messages, chat history."""
from __future__ import annotations

import sqlite3
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

SCHEMA = """
CREATE TABLE IF NOT EXISTS bots (
    bot_id        INTEGER PRIMARY KEY,
    token         TEXT NOT NULL,
    username      TEXT,
    owner_id      INTEGER,              -- NULL until claimed (self mode without OWNER_ID)
    claim_code    TEXT,
    managed       INTEGER NOT NULL DEFAULT 0,   -- 1 = hosted by the factory bot
    origin        TEXT NOT NULL DEFAULT 'own',  -- 'managed' (created via factory) | 'own' (user's BotFather bot)
    enabled       INTEGER NOT NULL DEFAULT 1,
    system_prompt TEXT,
    xai_api_key   TEXT,
    auto_draft    INTEGER NOT NULL DEFAULT 1,
    group_mode    TEXT NOT NULL DEFAULT 'mentions',  -- 'mentions' | 'all'
    created_at    REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS pending (
    id                     INTEGER PRIMARY KEY AUTOINCREMENT,
    bot_id                 INTEGER NOT NULL,
    chat_id                INTEGER NOT NULL,
    reply_to_message_id    INTEGER,
    business_connection_id TEXT,
    text                   TEXT NOT NULL,
    context                TEXT,         -- what triggered it (for regeneration)
    status                 TEXT NOT NULL DEFAULT 'pending',  -- pending|sending|sent|discarded|failed
    owner_card_message_id  INTEGER,
    created_at             REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS history (
    id       INTEGER PRIMARY KEY AUTOINCREMENT,
    bot_id   INTEGER NOT NULL,
    chat_id  INTEGER NOT NULL,
    role     TEXT NOT NULL,      -- 'user' | 'assistant'
    author   TEXT,
    text     TEXT NOT NULL,
    ts       REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_history ON history(bot_id, chat_id, id);
CREATE TABLE IF NOT EXISTS chats (
    bot_id   INTEGER NOT NULL,
    chat_id  INTEGER NOT NULL,
    title    TEXT,
    type     TEXT,
    active   INTEGER NOT NULL DEFAULT 1,
    last_seen REAL NOT NULL,
    PRIMARY KEY (bot_id, chat_id)
);
CREATE TABLE IF NOT EXISTS owner_state (
    bot_id   INTEGER PRIMARY KEY,
    editing_pending_id INTEGER
);
"""


@dataclass
class BotRecord:
    bot_id: int
    token: str
    username: str | None
    owner_id: int | None
    claim_code: str | None
    managed: bool
    origin: str
    enabled: bool
    system_prompt: str | None
    xai_api_key: str | None
    auto_draft: bool
    group_mode: str


@dataclass
class Pending:
    id: int
    bot_id: int
    chat_id: int
    reply_to_message_id: int | None
    business_connection_id: str | None
    text: str
    context: str | None
    status: str
    owner_card_message_id: int | None


class Storage:
    def __init__(self, path: str):
        if path != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self._db = sqlite3.connect(path, check_same_thread=False)
        self._db.row_factory = sqlite3.Row
        self._lock = threading.Lock()
        with self._lock:
            self._db.executescript(SCHEMA)
            cols = {r[1] for r in self._db.execute("PRAGMA table_info(bots)")}
            if "origin" not in cols:  # migrate databases created before 'origin' existed
                self._db.execute("ALTER TABLE bots ADD COLUMN origin TEXT NOT NULL DEFAULT 'own'")
            self._db.commit()

    def ensure_schema(self, script: str) -> None:
        """Run extra DDL on this database. Used by the Bot API plugin for update storage."""
        with self._lock:
            self._db.executescript(script)
            self._db.commit()

    def _exec(self, sql: str, params: tuple = ()) -> sqlite3.Cursor:
        with self._lock:
            cur = self._db.execute(sql, params)
            self._db.commit()
            return cur

    def _one(self, sql: str, params: tuple = ()) -> sqlite3.Row | None:
        with self._lock:
            return self._db.execute(sql, params).fetchone()

    def _all(self, sql: str, params: tuple = ()) -> list[sqlite3.Row]:
        with self._lock:
            return self._db.execute(sql, params).fetchall()

    # ---- bots -------------------------------------------------------------
    @staticmethod
    def _bot(row: sqlite3.Row | None) -> BotRecord | None:
        if row is None:
            return None
        return BotRecord(
            bot_id=row["bot_id"], token=row["token"], username=row["username"],
            owner_id=row["owner_id"], claim_code=row["claim_code"],
            managed=bool(row["managed"]), origin=row["origin"], enabled=bool(row["enabled"]),
            system_prompt=row["system_prompt"], xai_api_key=row["xai_api_key"],
            auto_draft=bool(row["auto_draft"]), group_mode=row["group_mode"],
        )

    def upsert_bot(self, bot_id: int, token: str, username: str | None,
                   owner_id: int | None, managed: bool, claim_code: str | None = None,
                   origin: str | None = None) -> BotRecord:
        existing = self.get_bot(bot_id)
        if existing:
            self._exec(
                "UPDATE bots SET token=?, username=?, managed=?, enabled=1, origin=COALESCE(?, origin), "
                "owner_id=COALESCE(owner_id, ?), claim_code=CASE WHEN owner_id IS NULL THEN ? ELSE NULL END "
                "WHERE bot_id=?",
                (token, username, int(managed), origin, owner_id, claim_code, bot_id),
            )
        else:
            self._exec(
                "INSERT INTO bots(bot_id, token, username, owner_id, claim_code, managed, origin, created_at) "
                "VALUES(?,?,?,?,?,?,?,?)",
                (bot_id, token, username, owner_id, None if owner_id else claim_code, int(managed),
                 origin or "own", time.time()),
            )
        return self.get_bot(bot_id)  # type: ignore[return-value]

    def get_bot(self, bot_id: int) -> BotRecord | None:
        return self._bot(self._one("SELECT * FROM bots WHERE bot_id=?", (bot_id,)))

    def list_bots(self, owner_id: int | None = None, managed: bool | None = None) -> list[BotRecord]:
        sql, params = "SELECT * FROM bots WHERE 1=1", []
        if owner_id is not None:
            sql += " AND owner_id=?"
            params.append(owner_id)
        if managed is not None:
            sql += " AND managed=?"
            params.append(int(managed))
        return [self._bot(r) for r in self._all(sql + " ORDER BY created_at", tuple(params))]  # type: ignore[misc]

    def set_owner(self, bot_id: int, owner_id: int) -> None:
        self._exec("UPDATE bots SET owner_id=?, claim_code=NULL WHERE bot_id=?", (owner_id, bot_id))

    def set_bot_field(self, bot_id: int, field: str, value: Any) -> None:
        allowed = {"enabled", "system_prompt", "xai_api_key", "auto_draft", "group_mode", "username"}
        if field not in allowed:
            raise ValueError(field)
        self._exec(f"UPDATE bots SET {field}=? WHERE bot_id=?", (value, bot_id))

    def delete_bot(self, bot_id: int) -> None:
        for t in ("bots", "pending", "history", "chats", "owner_state"):
            self._exec(f"DELETE FROM {t} WHERE bot_id=?", (bot_id,))

    # ---- pending ----------------------------------------------------------
    @staticmethod
    def _pending(row: sqlite3.Row | None) -> Pending | None:
        if row is None:
            return None
        return Pending(**{k: row[k] for k in row.keys() if k != "created_at"})

    def add_pending(self, bot_id: int, chat_id: int, text: str, reply_to_message_id: int | None = None,
                    business_connection_id: str | None = None, context: str | None = None) -> Pending:
        cur = self._exec(
            "INSERT INTO pending(bot_id, chat_id, reply_to_message_id, business_connection_id, text, context, created_at) "
            "VALUES(?,?,?,?,?,?,?)",
            (bot_id, chat_id, reply_to_message_id, business_connection_id, text, context, time.time()),
        )
        return self.get_pending(cur.lastrowid)  # type: ignore[arg-type,return-value]

    def get_pending(self, pid: int) -> Pending | None:
        return self._pending(self._one("SELECT * FROM pending WHERE id=?", (pid,)))

    def list_pending(self, bot_id: int) -> list[Pending]:
        rows = self._all("SELECT * FROM pending WHERE bot_id=? AND status='pending' ORDER BY id", (bot_id,))
        return [self._pending(r) for r in rows]  # type: ignore[misc]

    def update_pending(self, pid: int, **fields: Any) -> None:
        allowed = {"text", "status", "owner_card_message_id"}
        sets = ", ".join(f"{k}=?" for k in fields if k in allowed)
        if not sets:
            return
        self._exec(f"UPDATE pending SET {sets} WHERE id=?", (*[v for k, v in fields.items() if k in allowed], pid))

    def claim_pending(self, pid: int) -> bool:
        """Atomically move a draft from 'pending' to 'sending'. Only one caller can win,
        so a double tap or the owner and an agent confirming at once never sends twice."""
        return self._exec("UPDATE pending SET status='sending' WHERE id=? AND status='pending'", (pid,)).rowcount == 1

    def list_drafts(self, bot_ids: list[int], status: str | None = "pending", limit: int = 50) -> list[dict]:
        if not bot_ids:
            return []
        sql = (f"SELECT id, bot_id, chat_id, reply_to_message_id, text, status, created_at FROM pending "
               f"WHERE bot_id IN ({','.join('?' * len(bot_ids))})")
        params: list[Any] = list(bot_ids)
        if status:
            sql += " AND status=?"
            params.append(status)
        rows = self._all(sql + " ORDER BY id DESC LIMIT ?", (*params, limit))
        return [dict(r) for r in rows]

    # ---- owner edit state -------------------------------------------------
    def set_editing(self, bot_id: int, pid: int | None) -> None:
        self._exec("INSERT INTO owner_state(bot_id, editing_pending_id) VALUES(?,?) "
                   "ON CONFLICT(bot_id) DO UPDATE SET editing_pending_id=excluded.editing_pending_id", (bot_id, pid))

    def get_editing(self, bot_id: int) -> int | None:
        row = self._one("SELECT editing_pending_id FROM owner_state WHERE bot_id=?", (bot_id,))
        return row["editing_pending_id"] if row else None

    # ---- history / chats --------------------------------------------------
    def add_history(self, bot_id: int, chat_id: int, role: str, text: str, author: str | None = None,
                    limit: int = 50) -> None:
        self._exec("INSERT INTO history(bot_id, chat_id, role, author, text, ts) VALUES(?,?,?,?,?,?)",
                   (bot_id, chat_id, role, author, text, time.time()))
        self._exec("DELETE FROM history WHERE bot_id=? AND chat_id=? AND id NOT IN "
                   "(SELECT id FROM history WHERE bot_id=? AND chat_id=? ORDER BY id DESC LIMIT ?)",
                   (bot_id, chat_id, bot_id, chat_id, limit))

    def get_history(self, bot_id: int, chat_id: int, limit: int = 20) -> list[dict]:
        rows = self._all("SELECT role, author, text FROM history WHERE bot_id=? AND chat_id=? "
                         "ORDER BY id DESC LIMIT ?", (bot_id, chat_id, limit))
        return [dict(r) for r in reversed(rows)]

    def get_messages(self, bot_id: int, chat_id: int, limit: int = 20) -> list[dict]:
        rows = self._all("SELECT role, author, text, ts FROM history WHERE bot_id=? AND chat_id=? "
                         "ORDER BY id DESC LIMIT ?", (bot_id, chat_id, limit))
        return [dict(r) for r in reversed(rows)]

    def clear_history(self, bot_id: int, chat_id: int | None = None) -> None:
        if chat_id is None:
            self._exec("DELETE FROM history WHERE bot_id=?", (bot_id,))
        else:
            self._exec("DELETE FROM history WHERE bot_id=? AND chat_id=?", (bot_id, chat_id))

    def touch_chat(self, bot_id: int, chat_id: int, title: str | None, type_: str, active: bool = True) -> None:
        self._exec("INSERT INTO chats(bot_id, chat_id, title, type, active, last_seen) VALUES(?,?,?,?,?,?) "
                   "ON CONFLICT(bot_id, chat_id) DO UPDATE SET title=excluded.title, type=excluded.type, "
                   "active=excluded.active, last_seen=excluded.last_seen",
                   (bot_id, chat_id, title, type_, int(active), time.time()))

    def list_chats(self, bot_id: int) -> list[dict]:
        return [dict(r) for r in self._all(
            "SELECT chat_id, title, type, active, last_seen FROM chats WHERE bot_id=? ORDER BY last_seen DESC",
            (bot_id,))]

    def has_chat(self, bot_id: int, chat_id: int) -> bool:
        return self._one("SELECT 1 FROM chats WHERE bot_id=? AND chat_id=?", (bot_id, chat_id)) is not None
