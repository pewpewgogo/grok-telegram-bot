"""Managed mode: a "factory" bot where users register their own BotFather bots.

The user who registers a token becomes that bot's owner. Their bot then runs inside
this process; only they can control it.
"""
from __future__ import annotations

import html
import logging
import re

from aiogram import Bot, Dispatcher, F, Router
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ChatType, ParseMode
from aiogram.filters import Command
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message

from .hub import BotHub

log = logging.getLogger(__name__)

TOKEN_RE = re.compile(r"\b(\d{6,12}:[A-Za-z0-9_-]{30,})\b")

WELCOME = """👋 I host <b>Grok-powered Telegram bots</b>.

1. Open @BotFather, send /newbot and create your bot.
2. Send me the token BotFather gives you (I delete your message right away).
3. Open your new bot and press <b>Start</b>.

Your bot will listen to its DMs, group mentions and other events, draft replies with Grok, and send
<b>nothing</b> until you confirm. It obeys only you.

/newbot – register a bot token
/mybots – your bots (start / stop / remove)"""


def build_manager_router(hub: BotHub) -> Router:
    r = Router(name="manager")
    allowed = hub.settings.manager_allowed_users
    dm = F.chat.type == ChatType.PRIVATE

    def permitted(user_id: int) -> bool:
        return not allowed or user_id in allowed

    @r.message(dm, Command("start", "help"))
    async def start(m: Message):
        if not permitted(m.from_user.id):
            await m.answer("⛔️ This service is private.")
            return
        await m.answer(WELCOME)

    @r.message(dm, Command("newbot"))
    async def newbot(m: Message):
        if not permitted(m.from_user.id):
            await m.answer("⛔️ This service is private.")
            return
        await m.answer("Send me your bot token from @BotFather (looks like <code>123456:ABC-DEF…</code>).")

    @r.message(dm, F.text.regexp(TOKEN_RE))
    async def got_token(m: Message):
        token = TOKEN_RE.search(m.text).group(1)
        try:
            await m.delete()
        except Exception:
            pass
        if not permitted(m.from_user.id):
            await m.answer("⛔️ This service is private.")
            return
        try:
            bot_id, username = await hub.probe(token, **hub.bot_kwargs)
        except Exception as e:
            await m.answer(f"❌ Telegram rejected that token: {html.escape(str(e))}")
            return
        manager_me = await m.bot.me()
        if bot_id == manager_me.id:
            await m.answer("❌ That's my own token.")
            return
        existing = hub.storage.get_bot(bot_id)
        if existing and existing.owner_id not in (None, m.from_user.id):
            await m.answer("❌ This bot is already registered by another user. "
                           "If it's yours, revoke the token in @BotFather (/revoke) and send the new one.")
            return
        rec = hub.storage.upsert_bot(bot_id, token, username, m.from_user.id, managed=True)
        if rec.owner_id != m.from_user.id:
            hub.storage.set_owner(bot_id, m.from_user.id)
            rec = hub.storage.get_bot(bot_id)
        await hub.start_worker(rec)
        await m.answer(f"✅ @{html.escape(username)} is live and you (<code>{m.from_user.id}</code>) are its owner.\n\n"
                       f"👉 Open https://t.me/{username} and press <b>Start</b> so it can message you.\n\n"
                       f"Tip: to see all group messages (not only mentions), disable privacy in @BotFather "
                       f"(/setprivacy) or make the bot a group admin, then send /groupmode all to your bot.")

    def bots_keyboard(user_id: int) -> tuple[str, InlineKeyboardMarkup | None]:
        bots = hub.storage.list_bots(owner_id=user_id, managed=True)
        if not bots:
            return "You have no bots yet. /newbot", None
        rows, lines = [], []
        for b in bots:
            running = b.bot_id in hub.workers
            lines.append(f"{'🟢' if running else '⚪️'} @{html.escape(b.username or str(b.bot_id))}")
            rows.append([
                InlineKeyboardButton(text=f"{'⏸ Stop' if running else '▶️ Start'} @{b.username}",
                                     callback_data=f"m:{'stop' if running else 'start'}:{b.bot_id}"),
                InlineKeyboardButton(text="🗑 Remove", callback_data=f"m:del:{b.bot_id}"),
            ])
        return "\n".join(lines), InlineKeyboardMarkup(inline_keyboard=rows)

    @r.message(dm, Command("mybots"))
    async def mybots(m: Message):
        text, kb = bots_keyboard(m.from_user.id)
        await m.answer(text, reply_markup=kb)

    @r.callback_query(F.data.startswith("m:"))
    async def on_cb(cq: CallbackQuery):
        _, action, bid = cq.data.split(":")
        rec = hub.storage.get_bot(int(bid))
        if rec is None or rec.owner_id != cq.from_user.id:
            await cq.answer("Not your bot", show_alert=True)
            return
        if action == "stop":
            await hub.stop_worker(rec.bot_id)
            hub.storage.set_bot_field(rec.bot_id, "enabled", 0)
        elif action == "start":
            hub.storage.set_bot_field(rec.bot_id, "enabled", 1)
            await hub.start_worker(rec)
        elif action == "del":
            await hub.stop_worker(rec.bot_id)
            hub.storage.delete_bot(rec.bot_id)
        await cq.answer("Done")
        text, kb = bots_keyboard(cq.from_user.id)
        if cq.message:
            await cq.message.edit_text(text, reply_markup=kb)

    @r.message(dm)
    async def fallback(m: Message):
        await m.answer("Send /newbot to register a bot, or /mybots to manage yours.")

    return r


def build_manager(hub: BotHub, token: str) -> tuple[Dispatcher, Bot]:
    dp = Dispatcher()
    dp.include_router(build_manager_router(hub))
    bot = Bot(token, default=DefaultBotProperties(parse_mode=ParseMode.HTML), **hub.bot_kwargs)
    return dp, bot
