"""The Grok-powered Telegram bot ("worker").

One worker = one Telegram bot token. It:
  * remembers a single owner (Telegram user id) and obeys commands only from them;
  * listens to everything that happens to the bot (DMs, group mentions/replies, edits,
    channel posts, being added/removed, member changes, reactions, Telegram Business chats);
  * reports those events to the owner in a private chat;
  * drafts replies with Grok, and NEVER sends anything to anyone but the owner until the
    owner presses "Send" on the confirmation card.
"""
from __future__ import annotations

import asyncio
import html
import json
import logging
import secrets
from dataclasses import dataclass
from typing import Any

from aiogram import Bot, Dispatcher, F, Router
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ChatType, ParseMode
from aiogram.filters import Command, CommandObject, CommandStart
from aiogram.types import (
    BusinessConnection, CallbackQuery, ChatMemberUpdated, InlineKeyboardButton,
    InlineKeyboardMarkup, LinkPreviewOptions, Message, MessageReactionUpdated, ReplyParameters, User,
)

from .config import Settings
from .grok import GrokClient, GrokError
from .storage import BotRecord, Pending, Storage

log = logging.getLogger(__name__)

MAX_QUOTE = 1500
MAX_DRAFT = 3500

HELP = """<b>Owner commands</b> (only you can use them, only here in private):
/status – bot status and settings
/pending – list drafts waiting for your confirmation
/chats – chats the bot knows about (with ids)
/say <code>chat_id text</code> – prepare a message (you confirm before it is sent)
/draft <code>chat_id instruction</code> – Grok writes a message for that chat, you confirm
/prompt <code>text</code> – set Grok's system prompt (/prompt reset to restore default)
/autodraft on|off – draft a Grok reply automatically for every incoming message
/groupmode mentions|all – in groups react only to mentions/replies, or to every message
/setkey <code>xai-key</code> – use your own xAI API key (/setkey clear to remove)
/clear – forget Grok conversation history
/cancel – stop editing a draft

Any other text you send here is a private chat with Grok (only you see it).
Nothing is ever sent to other people until you press <b>✅ Send</b>."""


def _esc(s: str | None) -> str:
    return html.escape(s or "")


def _cut(s: str, n: int) -> str:
    return s if len(s) <= n else s[: n - 1] + "…"


def _who(u: User | None) -> str:
    if u is None:
        return "unknown"
    name = " ".join(x for x in (u.first_name, u.last_name) if x)
    at = f" @{u.username}" if u.username else ""
    return f"{_esc(name)}{_esc(at)} (<code>{u.id}</code>)"


def _chat_label(chat) -> str:
    if chat.type == ChatType.PRIVATE:
        return "private chat"
    return f"“{_esc(chat.title)}” (<code>{chat.id}</code>)"


def _msg_text(m: Message) -> str:
    if m.text:
        return m.text
    if m.caption:
        return f"[{m.content_type}] {m.caption}"
    return f"[{m.content_type}]"


@dataclass
class WorkerContext:
    settings: Settings
    storage: Storage
    grok: GrokClient
    bot_id: int
    events: Any = None  # agent.WebhookNotifier, set when WEBHOOK_URL is configured

    @property
    def record(self) -> BotRecord:
        rec = self.storage.get_bot(self.bot_id)
        assert rec is not None
        return rec

    def is_owner(self, user: User | None) -> bool:
        return user is not None and self.record.owner_id == user.id


# ---------------------------------------------------------------------------
# Grok prompting
# ---------------------------------------------------------------------------
def _history_messages(ctx: WorkerContext, chat_id: int) -> list[dict]:
    out = []
    for h in ctx.storage.get_history(ctx.bot_id, chat_id, ctx.settings.history_limit):
        content = h["text"] if h["role"] == "assistant" else f"{h['author'] or 'user'}: {h['text']}"
        out.append({"role": h["role"], "content": content})
    return out


async def generate_draft(ctx: WorkerContext, p: Pending) -> str:
    rec = ctx.record
    system = rec.system_prompt or ctx.settings.system_prompt
    me = f"@{rec.username}" if rec.username else "the bot"
    messages = [{"role": "system", "content": f"{system}\nYou are the Telegram bot {me}."}]
    messages += _history_messages(ctx, p.chat_id)
    meta = json.loads(p.context or "{}")
    if meta.get("kind") == "instruction":
        messages.append({"role": "user", "content":
                         f"[Owner instruction] Write the message to send to this chat: {meta.get('text', '')}"})
    elif not messages[-1:] or messages[-1]["role"] != "user":
        messages.append({"role": "user", "content": "[Owner instruction] Write a suitable reply to this chat."})
    return _cut(await ctx.grok.chat(messages, api_key=rec.xai_api_key), MAX_DRAFT)


# ---------------------------------------------------------------------------
# Owner notifications & confirmation cards
# ---------------------------------------------------------------------------
def card_keyboard(p: Pending) -> InlineKeyboardMarkup | None:
    if p.status != "pending":
        return None
    rows = []
    if p.text:
        rows.append([InlineKeyboardButton(text="✅ Send", callback_data=f"p:send:{p.id}"),
                     InlineKeyboardButton(text="✏️ Edit", callback_data=f"p:edit:{p.id}")])
        rows.append([InlineKeyboardButton(text="🔄 Regenerate", callback_data=f"p:regen:{p.id}"),
                     InlineKeyboardButton(text="❌ Discard", callback_data=f"p:drop:{p.id}")])
    else:
        rows.append([InlineKeyboardButton(text="🤖 Draft with Grok", callback_data=f"p:regen:{p.id}"),
                     InlineKeyboardButton(text="✏️ Write reply", callback_data=f"p:edit:{p.id}")])
        rows.append([InlineKeyboardButton(text="❌ Ignore", callback_data=f"p:drop:{p.id}")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


STATUS_LINE = {"sending": "⏳ <b>Sending…</b>", "sent": "✅ <b>Sent.</b>", "discarded": "❌ <b>Discarded.</b>",
               "failed": "⚠️ <b>Sending failed.</b>"}


def card_text(header: str, p: Pending, note: str | None = None) -> str:
    body = header
    if p.text:
        body += f"\n\n🤖 <b>Reply to send</b> → chat <code>{p.chat_id}</code>:\n<blockquote>{_esc(p.text)}</blockquote>"
    else:
        body += "\n\n<i>No draft yet.</i>"
    if p.status in STATUS_LINE:
        body += "\n\n" + STATUS_LINE[p.status]
    if note:
        body += f"\n\n{note}"
    return _cut(body, 4000)


class Worker:
    """Runs one Telegram bot with long polling."""

    def __init__(self, ctx: WorkerContext, bot: Bot):
        self.ctx = ctx
        self.bot = bot
        self.dp = Dispatcher()
        self.dp.include_router(build_router(ctx))
        self._task: asyncio.Task | None = None
        # card header text per pending id (kept in memory; regenerated if lost)
        self.dp["headers"] = {}

    @classmethod
    def create(cls, ctx: WorkerContext, token: str, **bot_kwargs) -> "Worker":
        bot = Bot(token, default=DefaultBotProperties(parse_mode=ParseMode.HTML), **bot_kwargs)
        return cls(ctx, bot)

    async def start(self) -> None:
        self._task = asyncio.create_task(
            self.dp.start_polling(self.bot, handle_signals=False, close_bot_session=True),
            name=f"worker-{self.ctx.bot_id}",
        )

    async def stop(self) -> None:
        try:
            await self.dp.stop_polling()
        except RuntimeError:
            pass  # not running
        if self._task:
            try:
                await asyncio.wait_for(self._task, timeout=10)
            except (asyncio.TimeoutError, asyncio.CancelledError, Exception):
                self._task.cancel()

    async def wait(self) -> None:
        if self._task:
            await self._task


async def notify_owner(bot: Bot, ctx: WorkerContext, text: str,
                       reply_markup: InlineKeyboardMarkup | None = None) -> Message | None:
    owner = ctx.record.owner_id
    if not owner:
        log.warning("bot %s has no owner yet; dropping notification", ctx.bot_id)
        return None
    try:
        return await bot.send_message(owner, _cut(text, 4000), reply_markup=reply_markup,
                                      link_preview_options=LinkPreviewOptions(is_disabled=True))
    except Exception as e:  # owner may not have pressed Start yet
        log.warning("cannot notify owner %s of bot %s: %s", owner, ctx.bot_id, e)
        return None


async def create_and_show_pending(bot: Bot, ctx: WorkerContext, headers: dict, header: str, *, chat_id: int,
                                  reply_to: int | None = None, business_connection_id: str | None = None,
                                  context: dict | None = None, text: str | None = None,
                                  auto_draft: bool | None = None) -> Pending:
    p = ctx.storage.add_pending(ctx.bot_id, chat_id, text or "", reply_to, business_connection_id,
                                json.dumps(context or {"kind": "reply"}))
    headers[p.id] = header
    note = None
    if not text and (ctx.record.auto_draft if auto_draft is None else auto_draft):
        try:
            draft = await generate_draft(ctx, p)
            ctx.storage.update_pending(p.id, text=draft)
            p = ctx.storage.get_pending(p.id)  # type: ignore[assignment]
        except GrokError as e:
            note = f"⚠️ Grok error: {_esc(str(e))}"
    msg = await notify_owner(bot, ctx, card_text(header, p, note), card_keyboard(p))
    if msg:
        ctx.storage.update_pending(p.id, owner_card_message_id=msg.message_id)
    return ctx.storage.get_pending(p.id)  # type: ignore[return-value]


async def refresh_card(bot: Bot, ctx: WorkerContext, headers: dict, p: Pending, note: str | None = None) -> None:
    header = headers.get(p.id, f"📝 Draft #{p.id}")
    text, kb = card_text(header, p, note), card_keyboard(p)
    if p.owner_card_message_id:
        try:
            await bot.edit_message_text(text=text, chat_id=ctx.record.owner_id,
                                        message_id=p.owner_card_message_id, reply_markup=kb)
            return
        except Exception as e:
            log.debug("edit card failed (%s); sending a new one", e)
    msg = await notify_owner(bot, ctx, text, kb)
    if msg:
        ctx.storage.update_pending(p.id, owner_card_message_id=msg.message_id)


async def send_pending(bot: Bot, ctx: WorkerContext, headers: dict, p: Pending, by: str = "owner") -> str | None:
    """Send an approved draft. Returns None on success, or the reason it was not sent."""
    if not p.text:
        await refresh_card(bot, ctx, headers, p, "⚠️ Nothing to send yet.")
        return "draft has no text"
    if not ctx.storage.claim_pending(p.id):
        cur = ctx.storage.get_pending(p.id)
        return f"draft is already {cur.status if cur else 'gone'}"
    try:
        kwargs = {}
        if p.reply_to_message_id:
            kwargs["reply_parameters"] = ReplyParameters(message_id=p.reply_to_message_id,
                                                         allow_sending_without_reply=True)
        if p.business_connection_id:
            kwargs["business_connection_id"] = p.business_connection_id
        # parse_mode=None: the approved text is sent exactly as written
        await bot.send_message(p.chat_id, p.text, parse_mode=None, **kwargs)
    except Exception as e:
        log.exception("send failed")
        ctx.storage.update_pending(p.id, status="pending")
        await refresh_card(bot, ctx, headers, ctx.storage.get_pending(p.id), f"⚠️ Sending failed: {_esc(str(e))}")
        return f"sending failed: {e}"
    ctx.storage.update_pending(p.id, status="sent")
    ctx.storage.add_history(ctx.bot_id, p.chat_id, "assistant", p.text)
    if ctx.storage.get_editing(ctx.bot_id) == p.id:
        ctx.storage.set_editing(ctx.bot_id, None)
    note = "🤖 Confirmed by your agent (AGENT_ALLOW_SEND is on)." if by == "agent" else None
    await refresh_card(bot, ctx, headers, ctx.storage.get_pending(p.id), note)
    if by == "agent":
        await notify_owner(bot, ctx, f"🤖 Your agent sent draft #{p.id} to <code>{p.chat_id}</code>.")
    return None


def _reply_needed_event(ctx: WorkerContext, m: Message, p: Pending) -> None:
    """Hand an incoming message that needs a reply to the webhook (if configured)."""
    if ctx.events is None or (m.from_user and (m.from_user.is_bot or ctx.is_owner(m.from_user))):
        return
    rec = ctx.record
    if not ctx.settings.agent_can_see(rec.owner_id, rec.managed):
        return
    ctx.events.reply_needed(rec, m, p)


# ---------------------------------------------------------------------------
# Router
# ---------------------------------------------------------------------------
def build_router(ctx: WorkerContext) -> Router:
    r = Router(name=f"worker-{ctx.bot_id}")
    owner_dm = F.chat.type == ChatType.PRIVATE

    def is_owner_msg(m: Message) -> bool:
        return ctx.is_owner(m.from_user)

    def addressed_to_bot(m: Message, bot_user_id: int) -> bool:
        if m.chat.type == ChatType.PRIVATE:
            return True
        if ctx.record.group_mode == "all":
            return True
        if m.reply_to_message and m.reply_to_message.from_user and m.reply_to_message.from_user.id == bot_user_id:
            return True
        uname = (ctx.record.username or "").lower()
        text = (m.text or m.caption or "")
        for ent in (m.entities or m.caption_entities or []):
            if ent.type == "mention" and uname and ent.extract_from(text).lower() == f"@{uname}":
                return True
            if ent.type == "text_mention" and ent.user and ent.user.id == bot_user_id:
                return True
        return False

    # ---------------- ownership claim (self mode without OWNER_ID) ----------
    @r.message(owner_dm, CommandStart(deep_link=True))
    async def start_with_code(m: Message, command: CommandObject, bot: Bot):
        rec = ctx.record
        if rec.owner_id is None and rec.claim_code and command.args and secrets.compare_digest(command.args,
                                                                                               rec.claim_code):
            ctx.storage.set_owner(ctx.bot_id, m.from_user.id)
            log.info("bot %s claimed by owner %s", ctx.bot_id, m.from_user.id)
            await m.answer(f"🔐 You are now the owner of this bot (id <code>{m.from_user.id}</code>).\n\n{HELP}")
            return
        if is_owner_msg(m):
            await m.answer(f"👋 Hi, owner!\n\n{HELP}")
        else:
            await report_foreign(m, bot, kind="command")

    # ---------------- callbacks (owner only) -------------------------------
    @r.callback_query()
    async def on_callback(cq: CallbackQuery, bot: Bot, headers: dict):
        if not ctx.is_owner(cq.from_user):
            await cq.answer()  # silently ignore non-owners
            return
        data = cq.data or ""
        if data.startswith("leave:"):
            chat_id = int(data.split(":", 1)[1])
            try:
                await bot.leave_chat(chat_id)
                ctx.storage.touch_chat(ctx.bot_id, chat_id, None, "group", active=False)
                await cq.answer("Left the chat")
                if isinstance(cq.message, Message):
                    await cq.message.edit_reply_markup(reply_markup=None)
            except Exception as e:
                await cq.answer(f"Failed: {e}", show_alert=True)
            return
        try:
            _, action, pid_s = data.split(":")
            p = ctx.storage.get_pending(int(pid_s))
        except ValueError:
            p = None
        if p is None or p.bot_id != ctx.bot_id:
            await cq.answer("Unknown draft")
            return
        if p.status != "pending":
            await cq.answer(f"Already {p.status}")
            return
        if cq.message and not p.owner_card_message_id:
            ctx.storage.update_pending(p.id, owner_card_message_id=cq.message.message_id)
            p = ctx.storage.get_pending(p.id)

        if action == "send":
            await cq.answer("Sending…")
            await send_pending(bot, ctx, headers, p)
        elif action == "drop":
            ctx.storage.update_pending(p.id, status="discarded")
            if ctx.storage.get_editing(ctx.bot_id) == p.id:
                ctx.storage.set_editing(ctx.bot_id, None)
            await cq.answer("Discarded")
            await refresh_card(bot, ctx, headers, ctx.storage.get_pending(p.id))
        elif action == "regen":
            await cq.answer("Asking Grok…")
            try:
                ctx.storage.update_pending(p.id, text=await generate_draft(ctx, p))
                await refresh_card(bot, ctx, headers, ctx.storage.get_pending(p.id))
            except GrokError as e:
                await refresh_card(bot, ctx, headers, p, f"⚠️ Grok error: {_esc(str(e))}")
        elif action == "edit":
            ctx.storage.set_editing(ctx.bot_id, p.id)
            await cq.answer()
            await notify_owner(bot, ctx, f"✏️ Send me the new text for draft #{p.id} "
                                         f"(it will be shown again for confirmation). /cancel to stop.")
        else:
            await cq.answer("Unknown action")

    # ---------------- owner commands (private chat only) -------------------
    owner_cmd = [owner_dm, F.func(is_owner_msg)]

    @r.message(*owner_cmd, Command("start", "help"))
    async def cmd_help(m: Message):
        await m.answer(f"👋 Hi, owner!\n\n{HELP}")

    @r.message(*owner_cmd, Command("status"))
    async def cmd_status(m: Message):
        rec = ctx.record
        await m.answer(
            f"🤖 @{_esc(rec.username)} (<code>{rec.bot_id}</code>)\n"
            f"Owner: <code>{rec.owner_id}</code>\n"
            f"Mode: {'managed' if rec.managed else 'self-hosted'}\n"
            f"Auto-draft: {'on' if rec.auto_draft else 'off'}\n"
            f"Group mode: {rec.group_mode}\n"
            f"Grok model: {_esc(ctx.grok.model)}\n"
            f"xAI key: {'own key' if rec.xai_api_key else ('server key' if ctx.grok.api_key else '❌ none')}\n"
            f"Pending drafts: {len(ctx.storage.list_pending(ctx.bot_id))}\n"
            f"System prompt: <i>{_esc(_cut(rec.system_prompt or ctx.settings.system_prompt, 300))}</i>")

    @r.message(*owner_cmd, Command("pending"))
    async def cmd_pending(m: Message, bot: Bot, headers: dict):
        items = ctx.storage.list_pending(ctx.bot_id)
        if not items:
            await m.answer("No drafts waiting for confirmation.")
            return
        for p in items[-10:]:
            ctx.storage.update_pending(p.id, owner_card_message_id=None)
            await refresh_card(bot, ctx, headers, ctx.storage.get_pending(p.id))

    @r.message(*owner_cmd, Command("chats"))
    async def cmd_chats(m: Message):
        chats = ctx.storage.list_chats(ctx.bot_id)
        if not chats:
            await m.answer("No chats yet.")
            return
        lines = [f"{'🟢' if c['active'] else '⚪️'} <code>{c['chat_id']}</code> {_esc(c['type'])} "
                 f"{_esc(c['title'] or '')}" for c in chats[:50]]
        await m.answer("\n".join(lines))

    def _parse_target(command: CommandObject) -> tuple[int, str] | None:
        if not command.args:
            return None
        parts = command.args.split(maxsplit=1)
        if len(parts) < 2:
            return None
        try:
            return int(parts[0]), parts[1].strip()
        except ValueError:
            return None

    @r.message(*owner_cmd, Command("say"))
    async def cmd_say(m: Message, command: CommandObject, bot: Bot, headers: dict):
        t = _parse_target(command)
        if not t:
            await m.answer("Usage: /say <code>chat_id text</code>")
            return
        await create_and_show_pending(bot, ctx, headers, f"📤 <b>Outgoing message</b> → <code>{t[0]}</code>",
                                      chat_id=t[0], text=t[1])

    @r.message(*owner_cmd, Command("draft"))
    async def cmd_draft(m: Message, command: CommandObject, bot: Bot, headers: dict):
        t = _parse_target(command)
        if not t:
            await m.answer("Usage: /draft <code>chat_id what to write</code>")
            return
        await create_and_show_pending(
            bot, ctx, headers, f"📤 <b>Grok draft</b> → <code>{t[0]}</code>\nInstruction: <i>{_esc(t[1])}</i>",
            chat_id=t[0], context={"kind": "instruction", "text": t[1]}, auto_draft=True)

    @r.message(*owner_cmd, Command("prompt"))
    async def cmd_prompt(m: Message, command: CommandObject):
        if not command.args:
            await m.answer("Usage: /prompt <code>text</code> or /prompt reset")
            return
        value = None if command.args.strip().lower() == "reset" else command.args.strip()
        ctx.storage.set_bot_field(ctx.bot_id, "system_prompt", value)
        await m.answer("✅ System prompt updated." if value else "✅ System prompt reset to default.")

    @r.message(*owner_cmd, Command("autodraft"))
    async def cmd_autodraft(m: Message, command: CommandObject):
        arg = (command.args or "").strip().lower()
        if arg not in ("on", "off"):
            await m.answer("Usage: /autodraft on|off")
            return
        ctx.storage.set_bot_field(ctx.bot_id, "auto_draft", int(arg == "on"))
        await m.answer(f"✅ Auto-draft {arg}.")

    @r.message(*owner_cmd, Command("groupmode"))
    async def cmd_groupmode(m: Message, command: CommandObject):
        arg = (command.args or "").strip().lower()
        if arg not in ("mentions", "all"):
            await m.answer("Usage: /groupmode mentions|all")
            return
        ctx.storage.set_bot_field(ctx.bot_id, "group_mode", arg)
        extra = ("\nℹ️ To see every group message, disable privacy mode in @BotFather "
                 "(/setprivacy → Disable) or make the bot a group admin.") if arg == "all" else ""
        await m.answer(f"✅ Group mode: {arg}.{extra}")

    @r.message(*owner_cmd, Command("setkey"))
    async def cmd_setkey(m: Message, command: CommandObject):
        arg = (command.args or "").strip()
        try:
            await m.delete()  # don't leave the key in chat history
        except Exception:
            pass
        if not arg:
            await m.answer("Usage: /setkey <code>xai-...</code> or /setkey clear")
            return
        ctx.storage.set_bot_field(ctx.bot_id, "xai_api_key", None if arg.lower() == "clear" else arg)
        await m.answer("✅ xAI key removed." if arg.lower() == "clear" else "✅ xAI key saved (message deleted).")

    @r.message(*owner_cmd, Command("clear"))
    async def cmd_clear(m: Message):
        ctx.storage.clear_history(ctx.bot_id)
        await m.answer("🧹 Conversation history cleared.")

    @r.message(*owner_cmd, Command("cancel"))
    async def cmd_cancel(m: Message):
        ctx.storage.set_editing(ctx.bot_id, None)
        await m.answer("OK, cancelled.")

    @r.message(*owner_cmd, F.text.startswith("/"))
    async def cmd_unknown(m: Message):
        await m.answer("Unknown command. /help")

    @r.message(*owner_cmd, F.text)
    async def owner_text(m: Message, bot: Bot, headers: dict):
        editing = ctx.storage.get_editing(ctx.bot_id)
        if editing:
            p = ctx.storage.get_pending(editing)
            ctx.storage.set_editing(ctx.bot_id, None)
            if p and p.status == "pending":
                ctx.storage.update_pending(p.id, text=_cut(m.text, MAX_DRAFT), owner_card_message_id=None)
                await refresh_card(bot, ctx, headers, ctx.storage.get_pending(p.id))
                return
        # Private chat between owner and Grok (replies go only to the owner).
        ctx.storage.add_history(ctx.bot_id, m.chat.id, "user", m.text, "owner")
        rec = ctx.record
        msgs = [{"role": "system", "content": "You are a helpful personal assistant for the bot owner."}]
        msgs += _history_messages(ctx, m.chat.id)
        await bot.send_chat_action(m.chat.id, "typing")
        try:
            answer = await ctx.grok.chat(msgs, api_key=rec.xai_api_key)
        except GrokError as e:
            await m.answer(f"⚠️ {_esc(str(e))}")
            return
        ctx.storage.add_history(ctx.bot_id, m.chat.id, "assistant", answer)
        for i in range(0, len(answer), 4000):
            await m.answer(answer[i:i + 4000], parse_mode=None)

    # ---------------- everything else: events to report ------------------
    async def report_foreign(m: Message, bot: Bot, kind: str) -> None:
        cmd = _esc(_cut(m.text or "", 200))
        await notify_owner(bot, ctx, f"🚫 Ignored command from {_who(m.from_user)} in {_chat_label(m.chat)}: "
                                     f"<code>{cmd}</code>")

    @r.message(F.text.startswith("/"), ~F.func(is_owner_msg))
    async def foreign_command(m: Message, bot: Bot):
        ctx.storage.touch_chat(ctx.bot_id, m.chat.id, m.chat.title or m.chat.full_name, m.chat.type)
        first = (m.text or "").split()[0]
        target = first.split("@", 1)[1].lower() if "@" in first else None
        if m.chat.type == ChatType.PRIVATE or target == (ctx.record.username or "").lower():
            await report_foreign(m, bot, "command")
        # Never executed, never answered.

    @r.message()
    async def incoming(m: Message, bot: Bot, headers: dict):
        """Any message seen by the bot that isn't an owner DM."""
        ctx.storage.touch_chat(ctx.bot_id, m.chat.id, m.chat.title or m.chat.full_name, m.chat.type)
        author = m.from_user.full_name if m.from_user else (m.sender_chat.title if m.sender_chat else "?")
        text = _msg_text(m)
        ctx.storage.add_history(ctx.bot_id, m.chat.id, "user", text, author,
                                limit=max(50, ctx.settings.history_limit))
        if is_owner_msg(m) and m.chat.type == ChatType.PRIVATE:
            return  # owner DM non-text (photos etc.) – nothing to do
        me = await bot.me()
        if not addressed_to_bot(m, me.id):
            return
        where = "💬 <b>Direct message</b>" if m.chat.type == ChatType.PRIVATE else \
            f"📣 <b>Mention</b> in {_chat_label(m.chat)}"
        header = (f"{where}\nFrom: {_who(m.from_user)}\n"
                  f"<blockquote>{_esc(_cut(text, MAX_QUOTE))}</blockquote>")
        p = await create_and_show_pending(bot, ctx, headers, header, chat_id=m.chat.id, reply_to=m.message_id)
        _reply_needed_event(ctx, m, p)

    @r.edited_message()
    async def edited(m: Message, bot: Bot):
        if is_owner_msg(m) and m.chat.type == ChatType.PRIVATE:
            return
        me = await bot.me()
        if addressed_to_bot(m, me.id):
            await notify_owner(bot, ctx, f"✏️ <b>Message edited</b> in {_chat_label(m.chat)} by {_who(m.from_user)}:"
                                         f"\n<blockquote>{_esc(_cut(_msg_text(m), MAX_QUOTE))}</blockquote>")

    @r.channel_post()
    async def channel_post(m: Message, bot: Bot):
        ctx.storage.touch_chat(ctx.bot_id, m.chat.id, m.chat.title, m.chat.type)
        await notify_owner(bot, ctx, f"📢 <b>Channel post</b> in {_chat_label(m.chat)}:\n"
                                     f"<blockquote>{_esc(_cut(_msg_text(m), MAX_QUOTE))}</blockquote>")

    @r.my_chat_member()
    async def my_member(u: ChatMemberUpdated, bot: Bot):
        new, old = u.new_chat_member.status, u.old_chat_member.status
        active = new in ("member", "administrator", "creator", "restricted")
        if u.chat.type == ChatType.PRIVATE:
            what = "▶️ started the bot" if active else "⛔️ blocked the bot"
            if not ctx.is_owner(u.from_user):
                await notify_owner(bot, ctx, f"👤 {_who(u.from_user)} {what}.")
            return
        ctx.storage.touch_chat(ctx.bot_id, u.chat.id, u.chat.title, u.chat.type, active=active)
        kb = None
        if active and old in ("left", "kicked"):
            what = "➕ <b>Bot added</b> to"
            if not ctx.is_owner(u.from_user):
                kb = InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(
                    text="🚪 Leave this chat", callback_data=f"leave:{u.chat.id}")]])
        elif not active:
            what = "➖ <b>Bot removed</b> from"
        else:
            what = f"🔧 <b>Bot rights changed</b> ({old} → {new}) in"
        await notify_owner(bot, ctx, f"{what} {_chat_label(u.chat)} by {_who(u.from_user)}.", kb)

    @r.chat_member()
    async def member(u: ChatMemberUpdated, bot: Bot):
        new, old = u.new_chat_member.status, u.old_chat_member.status
        await notify_owner(bot, ctx, f"👥 Member update in {_chat_label(u.chat)}: {_who(u.new_chat_member.user)} "
                                     f"{old} → {new}.")

    @r.message_reaction()
    async def reaction(u: MessageReactionUpdated, bot: Bot):
        emojis = " ".join(getattr(x, "emoji", "★") for x in u.new_reaction) or "(removed)"
        await notify_owner(bot, ctx, f"❤️ Reaction {emojis} by {_who(u.user)} on message {u.message_id} "
                                     f"in {_chat_label(u.chat)}.")

    # ---------------- Telegram Business (bot connected to owner's account) -
    @r.business_connection()
    async def business_conn(bc: BusinessConnection, bot: Bot):
        if not ctx.is_owner(bc.user):
            log.warning("ignoring business connection from non-owner %s", bc.user.id)
            return
        state = "connected ✅" if bc.is_enabled else "disconnected ⛔️"
        await notify_owner(bot, ctx, f"💼 Telegram Business {state}. I'll draft replies to your private chats; "
                                     f"nothing is sent without your confirmation.")

    @r.business_message()
    async def business_message(m: Message, bot: Bot, headers: dict):
        ctx.storage.touch_chat(ctx.bot_id, m.chat.id, m.chat.full_name, "business")
        author = m.from_user.full_name if m.from_user else "?"
        role = "assistant" if is_owner_msg(m) else "user"
        ctx.storage.add_history(ctx.bot_id, m.chat.id, role, _msg_text(m), author)
        if is_owner_msg(m):
            return  # owner wrote it themselves
        header = (f"💼 <b>Business chat</b> message\nFrom: {_who(m.from_user)}\n"
                  f"<blockquote>{_esc(_cut(_msg_text(m), MAX_QUOTE))}</blockquote>")
        p = await create_and_show_pending(bot, ctx, headers, header, chat_id=m.chat.id, reply_to=m.message_id,
                                          business_connection_id=m.business_connection_id)
        _reply_needed_event(ctx, m, p)

    return r
