"""Managed mode: a "factory" bot (e.g. @grok_bot_father_agent) that creates and hosts
Grok bots for users.

Two equal options for a user:
  1. Managed bot (Bot API 9.6+): the user presses "🤖 Create my Grok bot", Telegram asks
     them to confirm a name/username, creates the bot, and sends this factory a
     `managed_bot` update. The factory fetches the token itself with getManagedBotToken;
     the user never touches BotFather or a token.
  2. Own bot: the user presses "🔑 Use my own bot", creates a bot in @BotFather (or uses
     one they already have) and pastes its token here.

Either way, the Telegram user who created/registered the bot becomes its owner, and the
bot then runs inside this process, obeying only them.
"""
from __future__ import annotations

import html
import logging
import re

from aiogram import Bot, Dispatcher, F, Router
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ChatType, ParseMode
from aiogram.filters import Command
from aiogram.types import (
    CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, KeyboardButton,
    KeyboardButtonRequestManagedBot, ManagedBotUpdated, Message, ReplyKeyboardMarkup,
)

from .hub import BotHub

log = logging.getLogger(__name__)

TOKEN_RE = re.compile(r"\b(\d{6,12}:[A-Za-z0-9_-]{30,})\b")
CREATE_BUTTON_TEXT = "🤖 Create my Grok bot"
OWN_BUTTON_TEXT = "🔑 Use my own bot"

WELCOME = """👋 I create and host <b>Grok-powered Telegram bots</b>. Choose one option:

<b>1. 🤖 Create my Grok bot</b> (easiest)
I create the bot for you. Just confirm a name and username. No @BotFather, no token.

<b>2. 🔑 Use my own bot</b>
Create a bot in @BotFather yourself (or use one you already have) and send me its token.

Either way you are the owner, and the bot obeys only you. It:
• listens to its DMs, group mentions, replies and other events
• drafts replies with Grok and shows them to you first
• sends <b>nothing</b> until you press ✅ Send

/newbot – option 1 · /ownbot – option 2 · /mybots – manage your bots"""

OWN_BOT_HELP = """<b>🔑 Use my own bot</b>

1. Open @BotFather and send /newbot (skip this if you already have a bot).
2. Choose a name and a username ending in <code>bot</code>.
3. Copy the token BotFather gives you (looks like <code>123456789:AAH…</code>).
4. Paste it here. I delete your message right away, check the token and start your bot.

Then open your bot and press <b>Start</b>.
<i>Prefer to run it on your own server instead? See the repository's docs/SETUP.md.</i>"""


def suggested_username(first_name: str | None, username: str | None, user_id: int) -> str:
    base = re.sub(r"[^A-Za-z0-9_]", "", username or first_name or "") or f"u{user_id}"
    return (base[:22] + "_grok_bot").lstrip("_")


def create_keyboard(user) -> ReplyKeyboardMarkup:
    return ReplyKeyboardMarkup(
        keyboard=[[
            KeyboardButton(
                text=CREATE_BUTTON_TEXT,
                request_managed_bot=KeyboardButtonRequestManagedBot(
                    request_id=1,
                    suggested_name=f"{user.first_name}'s Grok"[:64],
                    suggested_username=suggested_username(user.first_name, user.username, user.id),
                ),
            ),
            KeyboardButton(text=OWN_BUTTON_TEXT),
        ]],
        resize_keyboard=True,
    )


async def enable_bot_management(bot: Bot) -> bool:
    """Best effort: allow this bot to create managed bots (same as the @BotFather toggle)."""
    try:
        await bot.set_my_settings(can_manage_bots=True)
        return True
    except Exception as e:
        log.warning("Could not enable bot management automatically (%s). Enable it in @BotFather → "
                    "your bot → Bot Settings → Bot Management.", e)
        return False


def build_manager_router(hub: BotHub) -> Router:
    r = Router(name="manager")
    allowed = hub.settings.manager_allowed_users
    dm = F.chat.type == ChatType.PRIVATE

    def permitted(user_id: int) -> bool:
        return not allowed or user_id in allowed

    async def register(owner_id: int, token: str, bot_id: int, username: str) -> tuple[bool, str]:
        existing = hub.storage.get_bot(bot_id)
        if existing and existing.owner_id not in (None, owner_id) and existing.managed:
            # A different person registered this bot before; only accept if Telegram says
            # ownership changed (managed_bot update) – handled by caller passing force.
            return False, "already registered by another user"
        rec = hub.storage.upsert_bot(bot_id, token, username, owner_id, managed=True, origin="own")
        if rec.owner_id != owner_id:
            hub.storage.set_owner(bot_id, owner_id)
            rec = hub.storage.get_bot(bot_id)
        hub.storage.set_bot_field(bot_id, "enabled", 1)
        await hub.start_worker(rec)
        return True, ""

    def ready_text(username: str, owner_id: int) -> str:
        return (f"✅ @{html.escape(username)} is live and you (<code>{owner_id}</code>) are its owner.\n\n"
                f"👉 Open https://t.me/{username} and press <b>Start</b> so it can message you.\n\n"
                f"Tip: to see all group messages (not only mentions), make the bot a group admin "
                f"(or disable privacy in @BotFather), then send /groupmode all to your bot.")

    # ------------------------------------------------------------------ start
    @r.message(dm, Command("start", "help", "newbot"))
    async def start(m: Message):
        if not permitted(m.from_user.id):
            await m.answer("⛔️ This service is private.")
            return
        await m.answer(WELCOME, reply_markup=create_keyboard(m.from_user))

    @r.message(dm, Command("ownbot"))
    @r.message(dm, F.text == OWN_BUTTON_TEXT)
    async def own_bot(m: Message):
        if not permitted(m.from_user.id):
            await m.answer("⛔️ This service is private.")
            return
        await m.answer(OWN_BOT_HELP)

    # ------------------------------------------ managed bot created / changed
    @r.managed_bot()
    async def on_managed_bot(u: ManagedBotUpdated, bot: Bot):
        owner, new_bot = u.user, u.bot_user
        if not permitted(owner.id):
            await bot.send_message(owner.id, "⛔️ This service is private, so I can't host your bot.")
            return
        try:
            token = await bot.get_managed_bot_token(user_id=new_bot.id)
        except Exception as e:
            log.exception("getManagedBotToken failed for %s", new_bot.id)
            await bot.send_message(owner.id, f"❌ Couldn't get the token for @{html.escape(new_bot.username or '')}: "
                                             f"{html.escape(str(e))}")
            return
        existing = hub.storage.get_bot(new_bot.id)
        # Telegram is the source of truth for managed bots: this update also fires when the
        # token or the owner changed, so always (re)assign the owner it reports.
        rec = hub.storage.upsert_bot(new_bot.id, token, new_bot.username, owner.id, managed=True,
                                     origin="managed")
        if rec.owner_id != owner.id:
            hub.storage.set_owner(new_bot.id, owner.id)
            rec = hub.storage.get_bot(new_bot.id)
        hub.storage.set_bot_field(new_bot.id, "enabled", 1)
        await hub.start_worker(rec)
        if existing is None:
            text = ready_text(new_bot.username or str(new_bot.id), owner.id)
        elif existing.owner_id != owner.id:
            text = f"🔑 You are now the owner of @{html.escape(new_bot.username or '')}. It's running."
        else:
            text = f"🔄 @{html.escape(new_bot.username or '')} got a new token and was restarted."
        try:
            await bot.send_message(owner.id, text)
        except Exception as e:
            log.warning("cannot message owner %s: %s", owner.id, e)

    @r.message(dm, F.managed_bot_created)
    async def on_created_service_message(m: Message):
        pass  # the managed_bot update above does the work; avoid a duplicate reply

    # --------------------------------------------- fallback: paste a token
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
        ok, why = await register(m.from_user.id, token, bot_id, username)
        if not ok:
            await m.answer("❌ This bot is already registered by another user. "
                           "If it's yours, revoke the token in @BotFather (/revoke) and send the new one.")
            return
        await m.answer(ready_text(username, m.from_user.id))

    # ---------------------------------------------------------------- mybots
    def bots_keyboard(user_id: int) -> tuple[str, InlineKeyboardMarkup | None]:
        bots = hub.storage.list_bots(owner_id=user_id, managed=True)
        if not bots:
            return "You have no bots yet. /newbot", None
        rows, lines = [], []
        for b in bots:
            running = b.bot_id in hub.workers
            kind = "created here" if b.origin == "managed" else "your own bot"
            lines.append(f"{'🟢' if running else '⚪️'} @{html.escape(b.username or str(b.bot_id))} · {kind}")
            row = [InlineKeyboardButton(text=f"{'⏸ Stop' if running else '▶️ Start'} @{b.username}",
                                        callback_data=f"m:{'stop' if running else 'start'}:{b.bot_id}")]
            if b.origin == "managed":
                row.append(InlineKeyboardButton(text="🔑 New token", callback_data=f"m:token:{b.bot_id}"))
            row.append(InlineKeyboardButton(text="🗑 Remove", callback_data=f"m:del:{b.bot_id}"))
            rows.append(row)
        return "\n".join(lines), InlineKeyboardMarkup(inline_keyboard=rows)

    @r.message(dm, Command("mybots"))
    async def mybots(m: Message):
        text, kb = bots_keyboard(m.from_user.id)
        await m.answer(text, reply_markup=kb)

    @r.callback_query(F.data.startswith("m:"))
    async def on_cb(cq: CallbackQuery, bot: Bot):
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
        elif action == "token":
            # Works for bots created through this factory (Telegram managed bots).
            try:
                token = await bot.replace_managed_bot_token(user_id=rec.bot_id)
            except Exception as e:
                await cq.answer(f"Can't rotate: {e}. For BotFather bots use /revoke there and paste the "
                                f"new token here.", show_alert=True)
                return
            hub.storage.upsert_bot(rec.bot_id, token, rec.username, rec.owner_id, managed=True, origin="managed")
            await hub.start_worker(hub.storage.get_bot(rec.bot_id))
        elif action == "del":
            await hub.stop_worker(rec.bot_id)
            hub.storage.delete_bot(rec.bot_id)
        await cq.answer("Done")
        text, kb = bots_keyboard(cq.from_user.id)
        if isinstance(cq.message, Message):
            await cq.message.edit_text(text, reply_markup=kb)

    @r.message(dm)
    async def fallback(m: Message):
        await m.answer(f"Choose <b>{CREATE_BUTTON_TEXT}</b> or <b>{OWN_BUTTON_TEXT}</b> below, "
                       f"or /mybots to manage your bots.",
                       reply_markup=create_keyboard(m.from_user))

    return r


def build_manager(hub: BotHub, token: str) -> tuple[Dispatcher, Bot]:
    dp = Dispatcher()
    dp.include_router(build_manager_router(hub))
    bot = Bot(token, default=DefaultBotProperties(parse_mode=ParseMode.HTML), **hub.bot_kwargs)
    return dp, bot
