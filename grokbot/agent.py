"""Optional integration with an external agent (e.g. a webhook-triggered routine).

Two independent pieces, both off by default:

* ``WebhookNotifier`` (WEBHOOK_URL): for each incoming message that needs a reply
  (a DM, a group mention/reply, a Telegram Business chat message) it POSTs a small JSON
  with the chat, sender, text and the id of the draft that is waiting for the owner.
  Edits, reactions, member changes, channel posts and the owner's own messages are not
  posted. No tokens or keys are ever in the payload. Capped by WEBHOOK_MAX_PER_HOUR.

* ``AgentServer`` (AGENT_API_PORT + AGENT_API_TOKEN): HTTP tools the agent can call,
  served both as an MCP endpoint (``POST /mcp``, JSON-RPC, stateless) and as plain JSON
  (``POST /api/tools/<name>``). Tools: list_chats, read_messages, list_drafts,
  update_draft and, only when AGENT_ALLOW_SEND=true, confirm_send.

Only bots allowed by ``Settings.agent_can_see`` are exposed (see AGENT_OWNERS).
"""
from __future__ import annotations

import asyncio
import collections
import hmac
import json
import logging
import time
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any

import aiohttp
from aiohttp import web

from .config import Settings
from .storage import BotRecord, Pending, Storage

if TYPE_CHECKING:
    from aiogram.types import Message

    from .hub import BotHub

log = logging.getLogger(__name__)

MAX_TEXT = 1500
MCP_PROTOCOL_VERSION = "2025-06-18"


# ---------------------------------------------------------------------------
# Webhook
# ---------------------------------------------------------------------------
def reply_needed_payload(rec: BotRecord, m: "Message", p: Pending) -> dict:
    text = m.text or (f"[{m.content_type}] {m.caption}" if m.caption else f"[{m.content_type}]")
    u = m.from_user
    sender = ({"id": u.id, "name": u.full_name, "username": u.username} if u else
              {"id": m.sender_chat.id, "name": m.sender_chat.title, "username": m.sender_chat.username}
              if m.sender_chat else None)
    chat_type = "business" if m.business_connection_id else str(m.chat.type)
    return {
        "event": "reply_needed",
        "bot": {"id": rec.bot_id, "username": rec.username},
        "chat": {"id": m.chat.id, "type": chat_type, "title": m.chat.title or m.chat.full_name},
        "sender": sender,
        "message_id": m.message_id,
        "text": text[:MAX_TEXT],
        "draft_id": p.id,
        "draft_text": p.text or None,
        "date": m.date.astimezone(timezone.utc).isoformat() if m.date else None,
    }


class WebhookNotifier:
    def __init__(self, settings: Settings, session: aiohttp.ClientSession | None = None):
        self.url = settings.webhook_url
        self.headers = {"Content-Type": "application/json", **settings.webhook_headers}
        self.format = settings.webhook_format
        self.max_per_hour = settings.webhook_max_per_hour
        self._session = session
        self._sent: collections.deque[float] = collections.deque()
        self._tasks: set[asyncio.Task] = set()
        self.skipped = 0

    def _allow(self) -> bool:
        now = time.monotonic()
        while self._sent and now - self._sent[0] > 3600:
            self._sent.popleft()
        if len(self._sent) >= self.max_per_hour:
            return False
        self._sent.append(now)
        return True

    def reply_needed(self, rec: BotRecord, m: "Message", p: Pending) -> None:
        """Queue a POST without blocking the bot. Drops the event if over the hourly cap."""
        if not self._allow():
            self.skipped += 1
            log.warning("webhook: hourly cap of %s reached, not posting draft #%s (owner still has the card)",
                        self.max_per_hour, p.id)
            return
        payload = reply_needed_payload(rec, m, p)
        t = asyncio.create_task(self.post(payload))
        self._tasks.add(t)
        t.add_done_callback(self._tasks.discard)

    async def post(self, payload: dict) -> bool:
        body = payload if self.format == "json" else {"text": json.dumps(payload, ensure_ascii=False)}
        if self._session is None:
            self._session = aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=15))
        try:
            async with self._session.post(self.url, json=body, headers=self.headers) as resp:
                if resp.status >= 300:
                    log.warning("webhook: %s answered %s for draft #%s", _host(self.url), resp.status,
                                payload.get("draft_id"))
                    return False
                return True
        except Exception as e:  # never let the webhook break the bot
            log.warning("webhook: post for draft #%s failed: %s", payload.get("draft_id"), e)
            return False

    async def close(self) -> None:
        if self._tasks:
            await asyncio.wait(self._tasks, timeout=5)
        if self._session is not None:
            await self._session.close()


def _host(url: str | None) -> str:
    try:
        return url.split("/")[2]  # type: ignore[union-attr]
    except (AttributeError, IndexError):
        return "webhook"


# ---------------------------------------------------------------------------
# Tools
# ---------------------------------------------------------------------------
class ToolError(Exception):
    pass


_BOT_ID = {"type": "integer", "description": "Bot id. Optional when only one bot is exposed."}
TOOL_SPECS: dict[str, dict] = {
    "list_chats": {
        "description": "List the chats the bot knows about, most recent first.",
        "inputSchema": {"type": "object", "properties": {"bot_id": _BOT_ID}},
    },
    "read_messages": {
        "description": "Read the latest messages of one chat (oldest first). role 'assistant' = sent by the bot.",
        "inputSchema": {"type": "object", "required": ["chat_id"], "properties": {
            "chat_id": {"type": "integer"},
            "limit": {"type": "integer", "minimum": 1, "maximum": 50, "default": 20},
            "bot_id": _BOT_ID}},
    },
    "list_drafts": {
        "description": "List reply drafts. By default only those still waiting for confirmation.",
        "inputSchema": {"type": "object", "properties": {
            "status": {"type": "string", "enum": ["pending", "sent", "discarded", "all"], "default": "pending"},
            "limit": {"type": "integer", "minimum": 1, "maximum": 100, "default": 20},
            "bot_id": _BOT_ID}},
    },
    "update_draft": {
        "description": "Replace the text of a pending draft. Nothing is sent: the owner sees the new text "
                       "on the confirmation card in Telegram.",
        "inputSchema": {"type": "object", "required": ["draft_id", "text"], "properties": {
            "draft_id": {"type": "integer"}, "text": {"type": "string", "minLength": 1, "maxLength": 3500}}},
    },
    "confirm_send": {
        "description": "Send a pending draft now, exactly as it is, without waiting for the owner to press "
                       "Send in Telegram. The owner is told it was sent by the agent.",
        "inputSchema": {"type": "object", "required": ["draft_id"], "properties": {
            "draft_id": {"type": "integer"}}},
    },
}


class AgentTools:
    def __init__(self, settings: Settings, storage: Storage, hub: "BotHub"):
        self.settings = settings
        self.storage = storage
        self.hub = hub

    # -- helpers --
    def names(self) -> list[str]:
        return [n for n in TOOL_SPECS if n != "confirm_send" or self.settings.agent_allow_send]

    def _bots(self) -> list[BotRecord]:
        return [b for b in self.storage.list_bots()
                if b.enabled and self.settings.agent_can_see(b.owner_id, b.managed)]

    def _bot(self, bot_id: Any) -> BotRecord:
        bots = self._bots()
        if bot_id is None:
            if len(bots) == 1:
                return bots[0]
            if not bots:
                raise ToolError("no bot is exposed to the agent (check AGENT_OWNERS)")
            raise ToolError("several bots are exposed, pass bot_id: " +
                            ", ".join(f"{b.bot_id} (@{b.username})" for b in bots))
        for b in bots:
            if b.bot_id == _int(bot_id, "bot_id"):
                return b
        raise ToolError(f"unknown bot_id {bot_id}")

    def _draft(self, draft_id: Any) -> tuple[BotRecord, Pending]:
        p = self.storage.get_pending(_int(draft_id, "draft_id"))
        allowed = {b.bot_id: b for b in self._bots()}
        if p is None or p.bot_id not in allowed:
            raise ToolError(f"unknown draft_id {draft_id}")
        return allowed[p.bot_id], p

    def _worker(self, bot_id: int):
        w = self.hub.workers.get(bot_id)
        if w is None:
            raise ToolError("that bot is not running")
        return w

    # -- dispatch --
    async def call(self, name: str, args: dict | None) -> Any:
        if name not in self.names():
            if name == "confirm_send":
                raise ToolError("confirm_send is disabled. The owner must press Send in Telegram "
                                "(or set AGENT_ALLOW_SEND=true).")
            raise ToolError(f"unknown tool {name}")
        args = args or {}
        if not isinstance(args, dict):
            raise ToolError("arguments must be an object")
        return await getattr(self, f"t_{name}")(args)

    async def t_list_chats(self, a: dict) -> dict:
        b = self._bot(a.get("bot_id"))
        chats = [{"chat_id": c["chat_id"], "title": c["title"], "type": c["type"], "active": bool(c["active"]),
                  "last_seen": _iso(c["last_seen"])} for c in self.storage.list_chats(b.bot_id)]
        return {"bot_id": b.bot_id, "chats": chats}

    async def t_read_messages(self, a: dict) -> dict:
        b = self._bot(a.get("bot_id"))
        chat_id = _int(a.get("chat_id"), "chat_id")
        if not self.storage.has_chat(b.bot_id, chat_id):
            raise ToolError(f"unknown chat_id {chat_id}")
        limit = max(1, min(50, _int(a.get("limit", 20), "limit")))
        msgs = [{"role": h["role"], "author": h["author"], "text": h["text"], "date": _iso(h["ts"])}
                for h in self.storage.get_messages(b.bot_id, chat_id, limit)]
        return {"bot_id": b.bot_id, "chat_id": chat_id, "messages": msgs}

    async def t_list_drafts(self, a: dict) -> dict:
        status = a.get("status", "pending")
        if status not in ("pending", "sent", "discarded", "all"):
            raise ToolError("status must be pending, sent, discarded or all")
        bot_ids = [self._bot(a["bot_id"]).bot_id] if a.get("bot_id") is not None else [b.bot_id for b in self._bots()]
        limit = max(1, min(100, _int(a.get("limit", 20), "limit")))
        rows = self.storage.list_drafts(bot_ids, None if status == "all" else status, limit)
        return {"drafts": [{"draft_id": r["id"], "bot_id": r["bot_id"], "chat_id": r["chat_id"],
                            "reply_to_message_id": r["reply_to_message_id"], "text": r["text"] or None,
                            "status": r["status"], "created": _iso(r["created_at"])} for r in rows]}

    async def t_update_draft(self, a: dict) -> dict:
        from .worker import MAX_DRAFT, refresh_card
        text = a.get("text")
        if not isinstance(text, str) or not text.strip():
            raise ToolError("text must be a non-empty string")
        if len(text) > MAX_DRAFT:
            raise ToolError(f"text is longer than {MAX_DRAFT} characters")
        b, p = self._draft(a.get("draft_id"))
        if p.status != "pending":
            raise ToolError(f"draft is already {p.status}")
        w = self._worker(b.bot_id)
        self.storage.update_pending(p.id, text=text)
        await refresh_card(w.bot, w.ctx, w.dp["headers"], self.storage.get_pending(p.id),
                           "✏️ Text updated by your agent. Nothing is sent until you press Send.")
        return {"draft_id": p.id, "status": "pending", "text": text}

    async def t_confirm_send(self, a: dict) -> dict:
        from .worker import send_pending
        b, p = self._draft(a.get("draft_id"))
        w = self._worker(b.bot_id)
        err = await send_pending(w.bot, w.ctx, w.dp["headers"], p, by="agent")
        if err:
            raise ToolError(err)
        return {"draft_id": p.id, "status": "sent", "chat_id": p.chat_id}


def _int(v: Any, name: str) -> int:
    if isinstance(v, bool):
        raise ToolError(f"{name} must be an integer")
    try:
        return int(v)
    except (TypeError, ValueError):
        raise ToolError(f"{name} must be an integer") from None


def _iso(ts: float | None) -> str | None:
    return datetime.fromtimestamp(ts, timezone.utc).isoformat() if ts else None


# ---------------------------------------------------------------------------
# HTTP server: MCP (JSON-RPC over POST /mcp) + plain JSON (POST /api/tools/<name>)
# ---------------------------------------------------------------------------
class AgentServer:
    def __init__(self, settings: Settings, tools: AgentTools):
        self.settings = settings
        self.tools = tools
        self.app = web.Application(middlewares=[self._auth])
        self.app.router.add_get("/healthz", self.healthz)
        self.app.router.add_post("/mcp", self.mcp)
        self.app.router.add_get("/mcp", self.mcp_get)
        self.app.router.add_get("/api/tools", self.api_list)
        self.app.router.add_post("/api/tools/{name}", self.api_call)
        self._runner: web.AppRunner | None = None

    @web.middleware
    async def _auth(self, request: web.Request, handler):
        if request.path != "/healthz":
            got = request.headers.get("Authorization", "")
            want = f"Bearer {self.settings.agent_api_token}"
            if not hmac.compare_digest(got.encode(), want.encode()):
                return web.json_response({"error": "unauthorized"}, status=401)
        return await handler(request)

    async def start(self) -> None:
        self._runner = web.AppRunner(self.app, access_log=None)
        await self._runner.setup()
        site = web.TCPSite(self._runner, self.settings.agent_api_host, self.settings.agent_api_port)
        await site.start()
        log.info("agent tools on http://%s:%s (MCP: /mcp, JSON: /api/tools/<name>), confirm_send %s",
                 self.settings.agent_api_host, self.settings.agent_api_port,
                 "ENABLED" if self.settings.agent_allow_send else "disabled")

    async def stop(self) -> None:
        if self._runner:
            await self._runner.cleanup()

    async def healthz(self, request: web.Request) -> web.Response:
        return web.json_response({"ok": True})

    # -- plain JSON --
    async def api_list(self, request: web.Request) -> web.Response:
        return web.json_response({"tools": [{"name": n, **TOOL_SPECS[n]} for n in self.tools.names()]})

    async def api_call(self, request: web.Request) -> web.Response:
        try:
            args = await request.json() if request.can_read_body else {}
        except ValueError:
            return web.json_response({"error": "body must be JSON"}, status=400)
        try:
            return web.json_response(await self.tools.call(request.match_info["name"], args))
        except ToolError as e:
            return web.json_response({"error": str(e)}, status=400)

    # -- MCP (streamable HTTP, stateless, JSON responses) --
    async def mcp_get(self, request: web.Request) -> web.Response:
        return web.Response(status=405, headers={"Allow": "POST"})

    async def mcp(self, request: web.Request) -> web.Response:
        try:
            msg = await request.json()
        except ValueError:
            return web.json_response(_rpc_err(None, -32700, "parse error"), status=400)
        if not isinstance(msg, dict):
            return web.json_response(_rpc_err(None, -32600, "invalid request"), status=400)
        if "id" not in msg:  # notification (e.g. notifications/initialized)
            return web.Response(status=202)
        mid, method, params = msg.get("id"), msg.get("method"), msg.get("params") or {}
        if method == "initialize":
            return web.json_response({"jsonrpc": "2.0", "id": mid, "result": {
                "protocolVersion": params.get("protocolVersion") or MCP_PROTOCOL_VERSION,
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": {"name": "grokbot", "version": "1.0"},
                "instructions": "Tools for the owner's Grok Telegram bot. Drafts wait for the owner's "
                                "confirmation in Telegram; confirm_send exists only if the owner enabled it."}})
        if method == "ping":
            return web.json_response({"jsonrpc": "2.0", "id": mid, "result": {}})
        if method == "tools/list":
            return web.json_response({"jsonrpc": "2.0", "id": mid, "result": {
                "tools": [{"name": n, **TOOL_SPECS[n]} for n in self.tools.names()]}})
        if method == "tools/call":
            try:
                out = await self.tools.call(params.get("name", ""), params.get("arguments"))
                result = {"content": [{"type": "text", "text": json.dumps(out, ensure_ascii=False)}],
                          "structuredContent": out, "isError": False}
            except ToolError as e:
                result = {"content": [{"type": "text", "text": str(e)}], "isError": True}
            return web.json_response({"jsonrpc": "2.0", "id": mid, "result": result})
        return web.json_response(_rpc_err(mid, -32601, f"method not found: {method}"))


def _rpc_err(mid: Any, code: int, message: str) -> dict:
    return {"jsonrpc": "2.0", "id": mid, "error": {"code": code, "message": message}}
