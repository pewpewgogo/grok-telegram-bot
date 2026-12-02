"""Offline end-to-end tests: real aiogram dispatching, fake Telegram API and fake Grok."""
from __future__ import annotations

import itertools
from datetime import datetime

import pytest
from aiogram import Bot
from aiogram.client.session.base import BaseSession
from aiogram.methods import (
    AnswerCallbackQuery, DeleteMessage, EditMessageText, GetMe, LeaveChat, SendChatAction, SendMessage,
    TelegramMethod,
)
from aiogram.types import Chat, Message, Update, User

from grokbot.config import Settings
from grokbot.grok import GrokClient
from grokbot.hub import BotHub
from grokbot.manager import build_manager
from grokbot.storage import Storage
from grokbot.worker import Worker, WorkerContext

BOT_ID, OWNER, STRANGER, GROUP = 1000, 1, 2, -100500
_ids = itertools.count(1)


class FakeSession(BaseSession):
    def __init__(self, bot_id=BOT_ID, username="my_grok_bot"):
        super().__init__()
        self.calls: list[TelegramMethod] = []
        self.me = User(id=bot_id, is_bot=True, first_name="Grok", username=username)

    async def make_request(self, bot, method, timeout=None):
        self.calls.append(method)
        if isinstance(method, GetMe):
            return self.me
        if isinstance(method, (SendMessage, EditMessageText)):
            chat_id = method.chat_id
            return Message(message_id=next(_ids), date=datetime.now(),
                           chat=Chat(id=chat_id, type="private" if chat_id > 0 else "supergroup"),
                           text=method.text, from_user=self.me)
        return True

    async def stream_content(self, *a, **kw):  # pragma: no cover
        yield b""

    async def close(self):
        pass

    def sent(self, chat_id=None):
        return [c for c in self.calls if isinstance(c, SendMessage) and (chat_id is None or c.chat_id == chat_id)]


class FakeGrok(GrokClient):
    def __init__(self):
        super().__init__("test-key", "grok-test")
        self.requests = []

    async def chat(self, messages, api_key=None, temperature=0.7):
        self.requests.append(messages)
        return f"DRAFT#{len(self.requests)}"


def user(uid, name="User", username=None):
    return User(id=uid, is_bot=False, first_name=name, username=username)


def msg_update(from_id, chat_id, text, chat_type=None, entities=None, reply_to=None, **extra):
    chat_type = chat_type or ("private" if chat_id > 0 else "supergroup")
    m = {"message_id": next(_ids), "date": int(datetime.now().timestamp()),
         "chat": {"id": chat_id, "type": chat_type, **({"title": "Test group"} if chat_id < 0 else
                                                        {"first_name": "X"})},
         "from": {"id": from_id, "is_bot": False, "first_name": f"U{from_id}"}, "text": text}
    if entities:
        m["entities"] = entities
    if text.startswith("/"):
        m["entities"] = [{"type": "bot_command", "offset": 0, "length": len(text.split()[0])}]
    if reply_to:
        m["reply_to_message"] = reply_to
    m.update(extra)
    return Update.model_validate({"update_id": next(_ids), "message": m})


def cb_update(from_id, data, msg_id=999):
    return Update.model_validate({"update_id": next(_ids), "callback_query": {
        "id": str(next(_ids)), "from": {"id": from_id, "is_bot": False, "first_name": "X"},
        "chat_instance": "ci", "data": data,
        "message": {"message_id": msg_id, "date": 0, "chat": {"id": from_id, "type": "private"}, "text": "card"}}})


@pytest.fixture
def env():
    settings = Settings(bot_token="x", owner_id=OWNER, db_path=":memory:")
    storage = Storage(":memory:")
    storage.upsert_bot(BOT_ID, "123:tok", "my_grok_bot", OWNER, managed=False)
    grok = FakeGrok()
    session = FakeSession()
    ctx = WorkerContext(settings, storage, grok, BOT_ID)
    w = Worker.create(ctx, "123456:" + "a" * 35, session=session)
    return w, session, storage, grok


async def feed(w, upd):
    await w.dp.feed_update(w.bot, upd)


async def test_stranger_dm_creates_card_for_owner_and_sends_nothing(env):
    w, s, st, grok = env
    await feed(w, msg_update(STRANGER, STRANGER, "hello bot"))
    assert s.sent(STRANGER) == []                       # nothing sent to the stranger
    cards = s.sent(OWNER)
    assert len(cards) == 1 and "hello bot" in cards[0].text and "DRAFT#1" in cards[0].text
    buttons = [b.callback_data for row in cards[0].reply_markup.inline_keyboard for b in row]
    assert any(b.startswith("p:send:") for b in buttons)
    assert len(st.list_pending(BOT_ID)) == 1


async def test_owner_confirms_then_message_is_sent(env):
    w, s, st, grok = env
    await feed(w, msg_update(STRANGER, STRANGER, "hi"))
    p = st.list_pending(BOT_ID)[0]
    await feed(w, cb_update(OWNER, f"p:send:{p.id}"))
    out = s.sent(STRANGER)
    assert len(out) == 1 and out[0].text == "DRAFT#1"
    assert out[0].reply_parameters.message_id == p.reply_to_message_id
    assert st.get_pending(p.id).status == "sent"
    # second press does not send twice
    await feed(w, cb_update(OWNER, f"p:send:{p.id}"))
    assert len(s.sent(STRANGER)) == 1


async def test_stranger_cannot_press_buttons(env):
    w, s, st, grok = env
    await feed(w, msg_update(STRANGER, STRANGER, "hi"))
    p = st.list_pending(BOT_ID)[0]
    await feed(w, cb_update(STRANGER, f"p:send:{p.id}"))
    assert s.sent(STRANGER) == []
    assert st.get_pending(p.id).status == "pending"


async def test_stranger_commands_are_ignored_and_reported(env):
    w, s, st, grok = env
    await feed(w, msg_update(STRANGER, STRANGER, "/prompt be evil"))
    await feed(w, msg_update(STRANGER, STRANGER, "/autodraft off"))
    assert st.get_bot(BOT_ID).system_prompt is None
    assert st.get_bot(BOT_ID).auto_draft is True
    assert s.sent(STRANGER) == []
    assert all("Ignored command" in c.text for c in s.sent(OWNER))


async def test_owner_commands_work(env):
    w, s, st, grok = env
    await feed(w, msg_update(OWNER, OWNER, "/autodraft off"))
    assert st.get_bot(BOT_ID).auto_draft is False
    await feed(w, msg_update(OWNER, OWNER, "/prompt Be brief"))
    assert st.get_bot(BOT_ID).system_prompt == "Be brief"
    await feed(w, msg_update(OWNER, OWNER, "/status"))
    assert "Auto-draft: off" in s.sent(OWNER)[-1].text


async def test_group_only_mentions_trigger_drafts(env):
    w, s, st, grok = env
    await feed(w, msg_update(STRANGER, GROUP, "random chatter"))
    assert s.sent(OWNER) == []
    text = "hey @my_grok_bot what's up"
    await feed(w, msg_update(STRANGER, GROUP, text,
                             entities=[{"type": "mention", "offset": 4, "length": 12}]))
    cards = s.sent(OWNER)
    assert len(cards) == 1 and "Mention" in cards[0].text
    assert s.sent(GROUP) == []
    # Grok got the group context including the earlier message
    ctx_text = " ".join(m["content"] for m in grok.requests[-1])
    assert "random chatter" in ctx_text


async def test_reply_to_bot_counts_as_mention(env):
    w, s, st, grok = env
    bot_msg = {"message_id": 5, "date": 0, "chat": {"id": GROUP, "type": "supergroup", "title": "G"},
               "from": {"id": BOT_ID, "is_bot": True, "first_name": "Grok"}, "text": "earlier"}
    await feed(w, msg_update(STRANGER, GROUP, "answer me", reply_to=bot_msg))
    assert len(s.sent(OWNER)) == 1


async def test_edit_flow(env):
    w, s, st, grok = env
    await feed(w, msg_update(STRANGER, STRANGER, "hi"))
    p = st.list_pending(BOT_ID)[0]
    await feed(w, cb_update(OWNER, f"p:edit:{p.id}"))
    await feed(w, msg_update(OWNER, OWNER, "My own words"))
    assert st.get_pending(p.id).text == "My own words"
    assert s.sent(STRANGER) == []                        # still not sent
    await feed(w, cb_update(OWNER, f"p:send:{p.id}"))
    assert s.sent(STRANGER)[0].text == "My own words"


async def test_regenerate_and_discard(env):
    w, s, st, grok = env
    await feed(w, msg_update(STRANGER, STRANGER, "hi"))
    p = st.list_pending(BOT_ID)[0]
    await feed(w, cb_update(OWNER, f"p:regen:{p.id}"))
    assert st.get_pending(p.id).text == "DRAFT#2"
    await feed(w, cb_update(OWNER, f"p:drop:{p.id}"))
    assert st.get_pending(p.id).status == "discarded"
    await feed(w, cb_update(OWNER, f"p:send:{p.id}"))
    assert s.sent(STRANGER) == []


async def test_say_requires_confirmation(env):
    w, s, st, grok = env
    await feed(w, msg_update(OWNER, OWNER, f"/say {GROUP} Hello everyone"))
    assert s.sent(GROUP) == []
    p = st.list_pending(BOT_ID)[0]
    assert p.text == "Hello everyone" and p.chat_id == GROUP
    await feed(w, cb_update(OWNER, f"p:send:{p.id}"))
    assert s.sent(GROUP)[0].text == "Hello everyone"


async def test_owner_dm_chat_with_grok_goes_only_to_owner(env):
    w, s, st, grok = env
    await feed(w, msg_update(OWNER, OWNER, "what is 2+2?"))
    assert s.sent(OWNER)[-1].text == "DRAFT#1"
    assert all(c.chat_id == OWNER for c in s.sent())


async def test_bot_added_to_group_by_stranger(env):
    w, s, st, grok = env
    upd = Update.model_validate({"update_id": 1, "my_chat_member": {
        "chat": {"id": GROUP, "type": "supergroup", "title": "G"},
        "from": {"id": STRANGER, "is_bot": False, "first_name": "S"}, "date": 0,
        "old_chat_member": {"status": "left", "user": {"id": BOT_ID, "is_bot": True, "first_name": "B"}},
        "new_chat_member": {"status": "member", "user": {"id": BOT_ID, "is_bot": True, "first_name": "B"}}}})
    await feed(w, upd)
    card = s.sent(OWNER)[0]
    assert "Bot added" in card.text
    assert card.reply_markup.inline_keyboard[0][0].callback_data == f"leave:{GROUP}"
    await feed(w, cb_update(OWNER, f"leave:{GROUP}"))
    assert any(isinstance(c, LeaveChat) and c.chat_id == GROUP for c in s.calls)


async def test_business_message_sent_with_connection_id(env):
    w, s, st, grok = env
    upd = Update.model_validate({"update_id": 1, "business_message": {
        "message_id": 77, "date": 0, "business_connection_id": "bc1",
        "chat": {"id": 555, "type": "private", "first_name": "Friend"},
        "from": {"id": 555, "is_bot": False, "first_name": "Friend"}, "text": "are you free tonight?"}})
    await feed(w, upd)
    p = st.list_pending(BOT_ID)[0]
    assert p.business_connection_id == "bc1"
    await feed(w, cb_update(OWNER, f"p:send:{p.id}"))
    out = s.sent(555)[0]
    assert out.business_connection_id == "bc1" and out.text == "DRAFT#1"


async def test_claim_flow():
    settings = Settings(bot_token="x", db_path=":memory:")
    st = Storage(":memory:")
    st.upsert_bot(BOT_ID, "t", "my_grok_bot", None, managed=False, claim_code="SECRET")
    s = FakeSession()
    w = Worker.create(WorkerContext(settings, st, FakeGrok(), BOT_ID), "123456:" + "a" * 35, session=s)
    await feed(w, msg_update(STRANGER, STRANGER, "/start WRONG"))
    assert st.get_bot(BOT_ID).owner_id is None
    await feed(w, msg_update(OWNER, OWNER, "/start SECRET"))
    assert st.get_bot(BOT_ID).owner_id == OWNER
    await feed(w, msg_update(STRANGER, STRANGER, "/start SECRET"))   # code is single-use
    assert st.get_bot(BOT_ID).owner_id == OWNER


async def test_manager_registers_bot_with_owner(monkeypatch):
    started = []

    async def fake_start(self):
        started.append(self.ctx.bot_id)
    monkeypatch.setattr(Worker, "start", fake_start)

    settings = Settings(mode="managed", manager_bot_token="m", db_path=":memory:")
    st = Storage(":memory:")
    user_session = FakeSession(bot_id=42424242, username="users_bot")
    hub = BotHub(settings, st, FakeGrok(), bot_kwargs={"session": user_session})
    dp, mbot = build_manager(hub, "999:" + "m" * 35)
    msession = FakeSession(bot_id=999, username="factory_bot")
    mbot.session = msession
    token = "42424242:" + "A" * 35
    await dp.feed_update(mbot, msg_update(OWNER, OWNER, token))
    rec = st.get_bot(42424242)
    assert rec and rec.owner_id == OWNER and rec.managed and rec.token == token and rec.origin == "own"
    assert started == [42424242]
    assert any(isinstance(c, DeleteMessage) for c in msession.calls)   # token message deleted
    # another user can't hijack it
    await dp.feed_update(mbot, msg_update(STRANGER, STRANGER, token))
    assert st.get_bot(42424242).owner_id == OWNER
    assert "already registered" in msession.sent(STRANGER)[-1].text


async def test_managed_bot_created_via_telegram(monkeypatch):
    from aiogram.methods import GetManagedBotToken, ReplaceManagedBotToken
    started = []

    async def fake_start(self):
        started.append(self.ctx.bot_id)
    monkeypatch.setattr(Worker, "start", fake_start)

    class FactorySession(FakeSession):
        async def make_request(self, bot, method, timeout=None):
            if isinstance(method, GetManagedBotToken):
                self.calls.append(method)
                return f"{method.user_id}:" + "T" * 35
            if isinstance(method, ReplaceManagedBotToken):
                self.calls.append(method)
                return f"{method.user_id}:" + "N" * 35
            return await super().make_request(bot, method, timeout)

    settings = Settings(mode="managed", manager_bot_token="m", db_path=":memory:")
    st = Storage(":memory:")
    hub = BotHub(settings, st, FakeGrok())
    dp, mbot = build_manager(hub, "999:" + "m" * 35)
    ms = FactorySession(bot_id=999, username="grok_bot_father_agent")
    mbot.session = ms

    # /start shows the "create bot" button
    await dp.feed_update(mbot, msg_update(OWNER, OWNER, "/start"))
    btn, own_btn = ms.sent(OWNER)[-1].reply_markup.keyboard[0]
    assert btn.request_managed_bot.request_id == 1
    assert btn.request_managed_bot.suggested_username.endswith("bot")
    assert own_btn.text == "🔑 Use my own bot" and own_btn.request_managed_bot is None

    def managed_update(user_id, bot_id):
        return Update.model_validate({"update_id": next(_ids), "managed_bot": {
            "user": {"id": user_id, "is_bot": False, "first_name": "Owner"},
            "bot": {"id": bot_id, "is_bot": True, "first_name": "G", "username": "owner_grok_bot"}}})

    await dp.feed_update(mbot, managed_update(OWNER, 777000111))
    rec = st.get_bot(777000111)
    assert rec.owner_id == OWNER and rec.token == "777000111:" + "T" * 35 and rec.managed
    assert rec.origin == "managed"
    assert started == [777000111]
    assert "is live" in ms.sent(OWNER)[-1].text

    # ownership transferred in Telegram -> new owner takes over
    await dp.feed_update(mbot, managed_update(STRANGER, 777000111))
    assert st.get_bot(777000111).owner_id == STRANGER

    # token rotation from /mybots, only by the current owner
    await dp.feed_update(mbot, cb_update(OWNER, "m:token:777000111"))
    assert not any(isinstance(c, ReplaceManagedBotToken) for c in ms.calls)
    await dp.feed_update(mbot, cb_update(STRANGER, "m:token:777000111"))
    assert st.get_bot(777000111).token == "777000111:" + "N" * 35


async def test_manager_own_bot_option_and_mybots(monkeypatch):
    async def fake_start(self):
        pass
    monkeypatch.setattr(Worker, "start", fake_start)
    settings = Settings(mode="managed", manager_bot_token="m", db_path=":memory:")
    st = Storage(":memory:")
    hub = BotHub(settings, st, FakeGrok(), bot_kwargs={"session": FakeSession(bot_id=42424242, username="mine_bot")})
    dp, mbot = build_manager(hub, "999:" + "m" * 35)
    ms = FakeSession(bot_id=999, username="grok_bot_father_agent")
    mbot.session = ms
    await dp.feed_update(mbot, msg_update(OWNER, OWNER, "🔑 Use my own bot"))
    assert "@BotFather" in ms.sent(OWNER)[-1].text
    await dp.feed_update(mbot, msg_update(OWNER, OWNER, "/ownbot"))
    assert "@BotFather" in ms.sent(OWNER)[-1].text
    await dp.feed_update(mbot, msg_update(OWNER, OWNER, "42424242:" + "A" * 35))
    st.upsert_bot(777, "777:" + "T" * 35, "made_bot", OWNER, managed=True, origin="managed")
    await dp.feed_update(mbot, msg_update(OWNER, OWNER, "/mybots"))
    out = ms.sent(OWNER)[-1]
    assert "@mine_bot · your own bot" in out.text and "@made_bot · created here" in out.text
    datas = {b.callback_data for row in out.reply_markup.inline_keyboard for b in row}
    assert "m:token:777" in datas and "m:token:42424242" not in datas


def test_storage_migrates_old_db(tmp_path):
    import sqlite3
    path = tmp_path / "old.sqlite3"
    db = sqlite3.connect(path)
    db.executescript("""CREATE TABLE bots (bot_id INTEGER PRIMARY KEY, token TEXT NOT NULL, username TEXT,
        owner_id INTEGER, claim_code TEXT, managed INTEGER NOT NULL DEFAULT 0, enabled INTEGER NOT NULL DEFAULT 1,
        system_prompt TEXT, xai_api_key TEXT, auto_draft INTEGER NOT NULL DEFAULT 1,
        group_mode TEXT NOT NULL DEFAULT 'mentions', created_at REAL NOT NULL);
        INSERT INTO bots(bot_id, token, owner_id, managed, created_at) VALUES (5, 't', 1, 1, 0);""")
    db.commit(); db.close()
    assert Storage(str(path)).get_bot(5).origin == "own"
