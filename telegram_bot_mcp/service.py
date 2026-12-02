"""Polling, owner lock, stored history, and the draft-then-send write path."""
from __future__ import annotations

import asyncio
import logging
import secrets
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any, Protocol

from .api import ALLOWED_UPDATES, BotApiError
from .config import Config
from .drafts import DraftStore, OutgoingDraft, SendBudget
from .normalize import normalize
from .redact import redact
from .store import PluginStore

log = logging.getLogger("telegram_bot_mcp")

MAX_TEXT = 4096
PAGE_DEFAULT = 30
PAGE_MAX = 100
PARSE_MODES = {
    "plain": None,
    "html": "HTML",
    "markdown": "Markdown",
    "markdownv2": "MarkdownV2",
}
SEND_CONFIRMATION = (
    "Not sent. Show the user this recipient and this exact text. After they say yes, "
    "call send_message again with the same chat, text, reply_to, and parse_mode plus this draft_id."
)
EDIT_CONFIRMATION = (
    "Not edited. Show the user this chat, message id, and exact text. After they say yes, "
    "call edit_message again with the same arguments plus this draft_id."
)
UNKNOWN_DRAFT = (
    "That draft_id is unknown, expired, or already used. Nothing was sent. "
    "Create a new draft and ask the user again."
)
CHANGED_DRAFT = (
    "These arguments differ from the draft the user was shown, so the draft was discarded "
    "and nothing was sent. Create a new draft and ask the user again."
)
WRITES_OFF = "Sending is turned off on this server (TELEGRAM_ENABLE_WRITES is not 1)."
DECLINED = "The user declined this in the confirmation prompt. Nothing was sent."
NO_PROMPT = (
    "This server only sends after the person approves a confirmation prompt "
    "(TELEGRAM_REQUIRE_HUMAN_CONFIRM), and this app cannot show one. Nothing was sent."
)
TOKEN_IN_USE = (
    "Another process is polling this bot token or a webhook is set. Give the plugin its own bot token; "
    "do not share one with a running grokbot"
)
CLAIM_TEXT = "You are now the owner of this bot. It will not run commands from anyone else."
WRONG_DATABASE = (
    "This database belongs to a different bot. "
    "Point TELEGRAM_DB_PATH at a new file before using another bot token."
)


class WrongDatabase(Exception):
    """The SQLite file was already bound to another bot id."""


class TelegramApi(Protocol):
    async def get_me(self) -> dict[str, Any]: ...

    async def get_updates(self, offset: int, timeout: int, allowed_updates: list[str]) -> list[dict[str, Any]]: ...

    async def get_chat(self, chat_id: str | int) -> dict[str, Any]: ...

    async def send_message(
        self, chat_id: str | int, text: str, *, reply_to: int | None = None, parse_mode: str | None = None,
    ) -> dict[str, Any]: ...

    async def edit_message_text(
        self, chat_id: str | int, message_id: int, text: str, *, parse_mode: str | None = None,
    ) -> dict[str, Any]: ...


@dataclass
class ToolFailure:
    code: str
    message: str
    retry_after_seconds: int | None = None


ToolResult = dict[str, Any] | ToolFailure
Sleep = Callable[[float], Awaitable[None]]


def _failure(code: str, message: str, retry_after: int | None = None) -> ToolFailure:
    return ToolFailure(code, message, retry_after)


def _parse_cursor(value: str | None) -> int | None | ToolFailure:
    if value is None or value == "":
        return None
    if not value.isdigit():
        return _failure("INVALID_CURSOR", "Drop the cursor and start that list again.")
    return int(value)


def _page_limit(limit: int) -> int | ToolFailure:
    if limit < 1 or limit > PAGE_MAX:
        return _failure("INVALID_INPUT", f"limit must be from 1 to {PAGE_MAX}.")
    return limit


def _check_text(text: str, parse_mode: str) -> ToolFailure | None:
    if parse_mode not in PARSE_MODES:
        return _failure("INVALID_INPUT", "parse_mode must be plain, html, markdown, or markdownv2.")
    if not text:
        return _failure("INVALID_INPUT", "text is empty.")
    if len(text) > MAX_TEXT:
        return _failure("INVALID_INPUT", f"text is longer than {MAX_TEXT} characters.")
    return None


def _same_chat(given: str, draft: OutgoingDraft) -> bool:
    value = given.strip()
    if value == draft.chat or value == str(draft.chat_id):
        return True
    return bool(draft.username) and value.lstrip("@").lower() == draft.username.lower()


def _chat_label(chat: dict[str, Any]) -> tuple[int | None, str, str | None, str | None]:
    chat_id = chat.get("id")
    if not isinstance(chat_id, int):
        return None, "", None, None
    username = chat.get("username") if isinstance(chat.get("username"), str) else None
    title = chat.get("title") if isinstance(chat.get("title"), str) else None
    if not title:
        names = [chat.get("first_name"), chat.get("last_name")]
        title = " ".join(part for part in names if isinstance(part, str) and part) or username or str(chat_id)
    chat_type = chat.get("type") if isinstance(chat.get("type"), str) else None
    return chat_id, title, username, chat_type


class Service:
    def __init__(
        self,
        config: Config,
        api: TelegramApi,
        store: PluginStore,
        *,
        now: Callable[[], float] | None = None,
        sleep: Sleep | None = None,
    ):
        self.config = config
        self.api = api
        self.store = store
        self._now = now or time.time
        self._sleep = sleep or asyncio.sleep
        self._stop = asyncio.Event()
        self._boot = asyncio.Lock()
        self.ready = False
        self.bot_id = 0
        self.username: str | None = None
        self.bot_name = ""
        self.drafts = DraftStore(self._now)
        self.budget = SendBudget(config.max_sends_per_hour, self._now)

    def stop(self) -> None:
        self._stop.set()

    def _api_failure(self, code: str, exc: BotApiError) -> ToolFailure:
        return _failure(code, redact(str(exc), [self.config.token]))

    async def ensure_ready(self) -> None:
        async with self._boot:
            if self.ready:
                return
            me = await self.api.get_me()
            bot_id = me.get("id")
            if not isinstance(bot_id, int):
                raise BotApiError("Telegram getMe did not return a bot id")
            username = me.get("username") if isinstance(me.get("username"), str) else None
            name = me.get("first_name") if isinstance(me.get("first_name"), str) else ""
            recorded = self.store.get_meta("bot_id")
            if recorded is not None and recorded != str(bot_id):
                raise WrongDatabase(WRONG_DATABASE)
            existing = self.store.get_bot(bot_id)
            claim_code = None
            if self.config.owner_id is None:
                if existing and existing.claim_code and existing.owner_id is None:
                    claim_code = existing.claim_code
                else:
                    claim_code = secrets.token_urlsafe(12)
            self.store.upsert_bot(
                bot_id, self.config.token, username, self.config.owner_id, False, claim_code,
            )
            if self.config.owner_id is not None:
                self.store.set_owner(bot_id, self.config.owner_id)
            self.store.set_meta("bot_id", str(bot_id))
            self.bot_id = bot_id
            self.username = username
            self.bot_name = name
            self.ready = True
            record = self.store.get_bot(bot_id)
            if record and record.owner_id is None:
                log.info("bot %s has no owner yet; call get_me for the one-time claim link", bot_id)
            else:
                log.info("bot %s owner is %s", bot_id, record.owner_id if record else None)

    async def poll_forever(self) -> None:
        while not self._stop.is_set():
            try:
                await self.ensure_ready()
                break
            except WrongDatabase as exc:
                log.error("%s", redact(str(exc), [self.config.token]))
                self._stop.set()
                return
            except BotApiError as exc:
                log.warning("getMe failed: %s", redact(str(exc), [self.config.token]))
                await self._sleep(2)
        if not self.ready:
            return
        raw_offset = self.store.get_meta(self._offset_key())
        if not (raw_offset and raw_offset.isdigit()):
            raw_offset = self.store.get_meta("update_offset")
        offset = int(raw_offset) if raw_offset and raw_offset.isdigit() else 0
        while not self._stop.is_set():
            try:
                updates = await self.api.get_updates(offset, self.config.poll_timeout, ALLOWED_UPDATES)
            except asyncio.CancelledError:
                raise
            except BotApiError as exc:
                message = redact(str(exc), [self.config.token])
                if "Conflict" in message:
                    log.error("getUpdates failed: %s. %s", message, TOKEN_IN_USE)
                    await self._sleep(30)
                else:
                    log.warning("getUpdates failed: %s", message)
                    await self._sleep(2)
                continue
            for update in updates:
                try:
                    await self.ingest(update)
                except Exception as exc:
                    log.warning("could not store an update: %s", redact(str(exc), [self.config.token]))
                update_id = update.get("update_id")
                if isinstance(update_id, int):
                    offset = update_id + 1
                    self.store.set_meta(self._offset_key(), str(offset))

    async def ingest(self, update: dict[str, Any]) -> None:
        if not self.ready:
            await self.ensure_ready()
        item = normalize(update)
        if item is None:
            return
        record = self.store.get_bot(self.bot_id)
        owner_id = record.owner_id if record else None
        claimed = False
        if (
            item.kind == "message"
            and item.chat_type == "private"
            and item.command == "start"
            and item.user_id is not None
            and owner_id is None
            and record is not None
            and record.claim_code
            and item.command_args
            and secrets.compare_digest(item.command_args, record.claim_code)
        ):
            self.store.set_owner(self.bot_id, item.user_id)
            owner_id = item.user_id
            claimed = True
            log.info("bot %s claimed by owner %s", self.bot_id, item.user_id)
        from_owner = item.user_id is not None and item.user_id == owner_id
        ignored = item.is_command and not from_owner
        self.store.add_update(
            self.bot_id, item, from_owner=from_owner, ignored_command=ignored, ts=self._now(),
        )
        if item.chat_id is not None:
            self.store.remember_chat(
                self.bot_id, item.chat_id, item.chat_title, item.chat_type, item.chat_username, item.chat_active,
            )
        log.debug("stored update_id=%s kind=%s chat_id=%s", item.update_id, item.kind, item.chat_id)
        if claimed and item.user_id is not None:
            try:
                await self.api.send_message(item.user_id, CLAIM_TEXT)
            except BotApiError as exc:
                log.warning("owner claim notice failed: %s", redact(str(exc), [self.config.token]))

    def _offset_key(self) -> str:
        return f"update_offset:{self.bot_id}"

    async def _opened(self) -> ToolFailure | None:
        try:
            await self.ensure_ready()
        except WrongDatabase as exc:
            return _failure("FORBIDDEN", str(exc))
        except BotApiError as exc:
            return self._api_failure("AUTH", exc)
        return None

    async def get_me(self) -> ToolResult:
        failure = await self._opened()
        if failure:
            return failure
        record = self.store.get_bot(self.bot_id)
        body: dict[str, Any] = {
            "ok": True,
            "id": self.bot_id,
            "username": self.username,
            "name": self.bot_name,
            "owner_id": record.owner_id if record else None,
            "writes_enabled": self.config.enable_writes,
        }
        if record and record.owner_id is None and record.claim_code and self.username:
            body["claim_url"] = f"https://t.me/{self.username}?start={record.claim_code}"
        return body

    async def list_chats(self, cursor: str | None, limit: int) -> ToolResult:
        bounded = _page_limit(limit)
        if isinstance(bounded, ToolFailure):
            return bounded
        failure = await self._opened()
        if failure:
            return failure
        parsed_cursor = _chat_cursor(cursor)
        if isinstance(parsed_cursor, ToolFailure):
            return parsed_cursor
        before_seen, before_chat = parsed_cursor
        chats, next_cursor = self.store.list_chat_page(self.bot_id, before_seen, before_chat, bounded)
        body: dict[str, Any] = {"ok": True, "chats": chats}
        if next_cursor:
            body["next_cursor"] = next_cursor
        return body

    async def list_updates(self, cursor: str | None, limit: int, chat: str | None) -> ToolResult:
        bounded = _page_limit(limit)
        if isinstance(bounded, ToolFailure):
            return bounded
        parsed = _parse_cursor(cursor)
        if isinstance(parsed, ToolFailure):
            return parsed
        failure = await self._opened()
        if failure:
            return failure
        chat_id = None
        if chat:
            chat_id = self.store.find_chat_id(self.bot_id, chat.strip())
            if chat_id is None:
                return _failure("NOT_FOUND", "No stored chat matches that id or @username.")
        updates, next_cursor = self.store.list_updates(self.bot_id, parsed or 0, bounded, chat_id)
        body: dict[str, Any] = {"ok": True, "updates": updates}
        if next_cursor is not None:
            body["next_cursor"] = str(next_cursor)
        return body

    async def read_messages(self, chat: str, cursor: str | None, limit: int) -> ToolResult:
        bounded = _page_limit(limit)
        if isinstance(bounded, ToolFailure):
            return bounded
        parsed = _parse_cursor(cursor)
        if isinstance(parsed, ToolFailure):
            return parsed
        failure = await self._opened()
        if failure:
            return failure
        chat_id = self.store.find_chat_id(self.bot_id, chat.strip())
        if chat_id is None:
            return _failure("NOT_FOUND", "No stored chat matches that id or @username.")
        messages, next_cursor = self.store.read_messages(self.bot_id, chat_id, parsed, bounded)
        body: dict[str, Any] = {"ok": True, "chat_id": chat_id, "messages": messages}
        if next_cursor is not None:
            body["next_cursor"] = str(next_cursor)
        return body

    async def get_chat_info(self, chat: str) -> ToolResult:
        target = chat.strip()
        if not target:
            return _failure("INVALID_INPUT", "chat is empty.")
        failure = await self._opened()
        if failure:
            return failure
        try:
            remote = await self.api.get_chat(target)
        except BotApiError:
            remote = None
        if isinstance(remote, dict):
            chat_id, title, username, chat_type = _chat_label(remote)
            if chat_id is None:
                return _failure("NOT_FOUND", "Telegram did not return that chat.")
            self.store.remember_chat(self.bot_id, chat_id, title, chat_type, username, None)
            return {
                "ok": True,
                "id": chat_id,
                "title": title,
                "type": chat_type,
                "username": username,
            }
        chat_id = self.store.find_chat_id(self.bot_id, target)
        if chat_id is None:
            return _failure("NOT_FOUND", "That chat is not in the stored history and Telegram did not return it.")
        row = self.store.chat_row(self.bot_id, chat_id)
        if row is None:
            return _failure("NOT_FOUND", "That chat is not in the stored history and Telegram did not return it.")
        return {
            "ok": True,
            "id": row["chat_id"],
            "title": row["title"],
            "type": row["type"],
            "username": row["username"],
        }

    async def prepare_send(
        self, chat: str, text: str, reply_to: int | None, parse_mode: str,
    ) -> ToolResult:
        return await self._prepare("send", chat, text, parse_mode, reply_to=reply_to, message_id=None)

    async def prepare_edit(self, chat: str, message_id: int, text: str, parse_mode: str) -> ToolResult:
        return await self._prepare("edit", chat, text, parse_mode, reply_to=None, message_id=message_id)

    def prompt_for(
        self,
        kind: str,
        draft_id: str | None,
        chat: str,
        text: str,
        parse_mode: str,
        reply_to: int | None,
        message_id: int | None,
    ) -> str | None:
        """The confirmation prompt when this call could still be sent. None skips the prompt."""
        if not draft_id or not self._arguments_match(kind, draft_id, chat, text, parse_mode, reply_to, message_id):
            return None
        draft = self.drafts.peek(draft_id)
        if draft is None or self.config.allowlist.refusal(draft.chat_id, draft.username) or self.budget.wait_seconds():
            return None
        return _describe(draft)

    async def commit(
        self,
        kind: str,
        draft_id: str,
        chat: str,
        text: str,
        parse_mode: str,
        reply_to: int | None,
        message_id: int | None,
        decision: str,
    ) -> ToolResult:
        if not self.config.enable_writes:
            return _failure("FORBIDDEN", WRITES_OFF)
        draft = self.drafts.peek(draft_id)
        if draft is None or draft.kind != kind:
            return _failure("INVALID_INPUT", UNKNOWN_DRAFT)
        if not self._arguments_match(kind, draft_id, chat, text, parse_mode, reply_to, message_id):
            self.drafts.discard(draft_id)
            return _failure("INVALID_INPUT", CHANGED_DRAFT)
        refusal = self.config.allowlist.refusal(draft.chat_id, draft.username)
        if refusal:
            return _failure("FORBIDDEN", refusal)
        wait = self.budget.wait_seconds()
        if wait:
            return _failure(
                "WRITE_LIMIT",
                f"This server sends at most {self.budget.max_per_hour} messages an hour and that limit is reached. "
                "Nothing was sent.",
                wait,
            )
        if decision == "declined":
            self.drafts.discard(draft_id)
            return _failure("DECLINED", DECLINED)
        if decision == "none" and self.config.require_human_confirm:
            return _failure("FORBIDDEN", NO_PROMPT)
        if decision not in ("accepted", "none"):
            self.drafts.discard(draft_id)
            return _failure("DECLINED", DECLINED)
        claimed = self.drafts.claim(draft_id)
        if claimed is None:
            return _failure("INVALID_INPUT", UNKNOWN_DRAFT)
        self.budget.spend()
        mode = PARSE_MODES[claimed.parse_mode]
        try:
            if claimed.kind == "edit":
                if claimed.message_id is None:
                    return _failure("INVALID_INPUT", "message_id is required.")
                sent = await self.api.edit_message_text(
                    claimed.chat_id, claimed.message_id, claimed.text, parse_mode=mode,
                )
                tool = "edit_message"
            else:
                sent = await self.api.send_message(
                    claimed.chat_id, claimed.text, reply_to=claimed.reply_to, parse_mode=mode,
                )
                tool = "send_message"
        except BotApiError as exc:
            return self._api_failure("TELEGRAM", exc)
        message_id_out = sent.get("message_id")
        log.info("%s chat_id=%s message_id=%s", tool, claimed.chat_id, message_id_out)
        return {"ok": True, "sent": True, "chat_id": claimed.chat_id, "message_id": message_id_out}

    async def _prepare(
        self,
        kind: str,
        chat: str,
        text: str,
        parse_mode: str,
        *,
        reply_to: int | None,
        message_id: int | None,
    ) -> ToolResult:
        if not self.config.enable_writes:
            return _failure("FORBIDDEN", WRITES_OFF)
        problem = _check_text(text, parse_mode)
        if problem:
            return problem
        if kind == "edit" and message_id is None:
            return _failure("INVALID_INPUT", "message_id is required.")
        failure = await self._opened()
        if failure:
            return failure
        try:
            remote = await self.api.get_chat(chat.strip())
        except BotApiError as exc:
            return self._api_failure("NOT_FOUND", exc)
        chat_id, title, username, chat_type = _chat_label(remote)
        if chat_id is None:
            return _failure("NOT_FOUND", "Telegram did not return that chat.")
        refusal = self.config.allowlist.refusal(chat_id, username)
        if refusal:
            return _failure("FORBIDDEN", refusal)
        self.store.remember_chat(self.bot_id, chat_id, title, chat_type, username, None)
        draft = OutgoingDraft(
            kind=kind,
            chat=chat.strip(),
            chat_id=chat_id,
            title=title,
            username=username,
            text=text,
            parse_mode=parse_mode,
            reply_to=reply_to,
            message_id=message_id,
        )
        draft_id, expires = self.drafts.create(draft)
        shown: dict[str, Any] = {
            "draft_id": draft_id,
            "chat_id": chat_id,
            "title": title,
            "username": username,
            "text": text,
            "parse_mode": parse_mode,
            "expires_in_seconds": expires,
        }
        if reply_to is not None:
            shown["reply_to"] = reply_to
        if message_id is not None:
            shown["message_id"] = message_id
        return {
            "ok": True,
            "sent": False,
            "draft": shown,
            "confirmation": EDIT_CONFIRMATION if kind == "edit" else SEND_CONFIRMATION,
        }

    def _arguments_match(
        self,
        kind: str,
        draft_id: str,
        chat: str,
        text: str,
        parse_mode: str,
        reply_to: int | None,
        message_id: int | None,
    ) -> bool:
        draft = self.drafts.peek(draft_id)
        if draft is None or draft.kind != kind:
            return False
        if not _same_chat(chat, draft) or text != draft.text or parse_mode != draft.parse_mode:
            return False
        if kind == "send" and reply_to != draft.reply_to:
            return False
        if kind == "edit" and message_id != draft.message_id:
            return False
        return True


def _describe(draft: OutgoingDraft) -> str:
    who = draft.title or str(draft.chat_id)
    named = f" (@{draft.username})" if draft.username else ""
    if draft.kind == "edit":
        lead = f"Edit message {draft.message_id} in {who}{named} (id {draft.chat_id}) to this text?"
    else:
        lead = f"Send this message to {who}{named} (id {draft.chat_id})?"
    lines = [lead, draft.text]
    if draft.reply_to is not None:
        lines.append(f"In reply to message {draft.reply_to}.")
    if draft.parse_mode != "plain":
        lines.append(f"parse_mode: {draft.parse_mode}")
    return "\n".join(lines)


def _chat_cursor(cursor: str | None) -> tuple[float | None, int | None] | ToolFailure:
    if cursor is None or cursor == "":
        return None, None
    seen, separator, chat = cursor.partition(":")
    if not separator:
        return _failure("INVALID_CURSOR", "Drop the cursor and start that list again.")
    try:
        return float(seen), int(chat)
    except ValueError:
        return _failure("INVALID_CURSOR", "Drop the cursor and start that list again.")
