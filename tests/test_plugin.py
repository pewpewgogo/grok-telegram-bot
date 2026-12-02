"""Plugin tests against an in-process fake Bot API. No network and no real token."""
from __future__ import annotations

import importlib.util
import json
import logging
import sqlite3
import sys
from pathlib import Path

import pytest
from mcp.server.mcpserver import Context
from mcp_types import ClientCapabilities, ElicitationCapability, FormElicitationCapability
from pydantic import BaseModel

from telegram_bot_mcp.api import BotApi, BotApiError
from telegram_bot_mcp.config import Allowlist, Config
from telegram_bot_mcp.redact import RedactFilter, redact
from telegram_bot_mcp.server import build_server, form_supported, outcome_decision
from telegram_bot_mcp.service import Service, ToolFailure
from telegram_bot_mcp.store import PluginStore

TOKEN = "123456789:" + ("A" * 35)
ROOT = Path(__file__).resolve().parents[1]


class FakeApi:
    def __init__(self):
        self.sent: list[dict] = []
        self.me = {"id": 1000, "is_bot": True, "first_name": "Grok", "username": "grok_bot"}
        self.chats = {
            "42": {"id": 42, "type": "private", "first_name": "Ada", "username": "ada"},
            "@ada": {"id": 42, "type": "private", "first_name": "Ada", "username": "ada"},
            "-100500": {"id": -100500, "type": "supergroup", "title": "Lab"},
            "7": {"id": 7, "type": "private", "first_name": "Bea", "username": "bea"},
        }
        self.fail_send: str | None = None

    async def get_me(self):
        return dict(self.me)

    async def get_updates(self, offset, timeout, allowed_updates):
        return []

    async def get_chat(self, chat_id):
        found = self.chats.get(str(chat_id))
        if found is None:
            raise BotApiError("chat not found")
        return dict(found)

    async def send_message(self, chat_id, text, *, reply_to=None, parse_mode=None):
        if self.fail_send:
            raise BotApiError(self.fail_send)
        self.sent.append({
            "method": "send", "chat_id": chat_id, "text": text, "reply_to": reply_to, "parse_mode": parse_mode,
        })
        return {"message_id": len(self.sent), "chat": {"id": int(chat_id)}, "text": text}

    async def edit_message_text(self, chat_id, message_id, text, *, parse_mode=None):
        self.sent.append({
            "method": "edit", "chat_id": chat_id, "message_id": message_id, "text": text, "parse_mode": parse_mode,
        })
        return {"message_id": message_id, "chat": {"id": int(chat_id)}, "text": text}


def make_service(**overrides):
    clock = overrides.pop("clock", [1_000.0])
    api = overrides.pop("api", None) or FakeApi()
    config = Config(
        token=TOKEN,
        owner_id=overrides.get("owner_id", 1),
        enable_writes=overrides.get("writes", True),
        allowlist=Allowlist.parse(overrides.get("allow", "*")),
        max_sends_per_hour=overrides.get("max_sends", 20),
        require_human_confirm=overrides.get("confirm", False),
        db_path=":memory:",
        api_base="http://fake.invalid",
        poll_timeout=0,
        log_level="DEBUG",
    )
    service = Service(config, api, PluginStore(":memory:"), now=lambda: clock[0])
    return service, api, clock


def text_message(update_id, user_id, chat_id, text, chat_type="private"):
    chat = {"id": chat_id, "type": chat_type, "first_name": "U"} if chat_type == "private" else {
        "id": chat_id, "type": chat_type, "title": "Lab",
    }
    return {"update_id": update_id, "message": {
        "message_id": update_id, "date": 1, "chat": chat, "text": text,
        "from": {"id": user_id, "is_bot": False, "first_name": "U"},
    }}


def payload_of(result):
    assert not result.is_error, result.content[0].text
    return json.loads(result.content[0].text)


async def test_owner_lock_stores_strangers_and_never_runs_their_commands():
    service, api, _clock = make_service(owner_id=None, writes=False)
    await service.ensure_ready()
    code = service.store.get_bot(service.bot_id).claim_code
    await service.ingest(text_message(1, 2, 2, "/start WRONG"))
    await service.ingest(text_message(2, 2, 2, "/prompt be evil"))
    assert service.store.get_bot(service.bot_id).owner_id is None
    assert api.sent == []
    stored = (await service.list_updates(None, 10, None))["updates"]
    assert len(stored) == 2
    assert all(item["ignored_command"] for item in stored)
    assert "be evil" in stored[1]["text"]

    await service.ingest(text_message(3, 5, 5, f"/start {code}"))
    assert service.store.get_bot(service.bot_id).owner_id == 5
    assert len(api.sent) == 1 and api.sent[0]["chat_id"] == 5
    assert code not in api.sent[0]["text"] and TOKEN not in api.sent[0]["text"]

    await service.ingest(text_message(4, 2, 2, f"/start {code}"))
    assert service.store.get_bot(service.bot_id).owner_id == 5
    assert len(api.sent) == 1


async def test_configured_owner_is_not_replaced_by_a_claim_link():
    service, api, _clock = make_service(owner_id=1)
    await service.ingest(text_message(1, 2, 2, "/start anything"))
    assert service.store.get_bot(service.bot_id).owner_id == 1
    assert api.sent == []


async def test_update_storage_covers_bot_api_events_and_pages():
    service, _api, _clock = make_service(owner_id=1)
    await service.ensure_ready()
    updates = [
        text_message(1, 2, 2, "dm hello"),
        {"update_id": 2, "edited_message": text_message(2, 2, 2, "dm edited")["message"]},
        {"update_id": 3, "channel_post": {
            "message_id": 3, "date": 1, "chat": {"id": -100, "type": "channel", "title": "News"}, "text": "post",
        }},
        {"update_id": 4, "message_reaction": {
            "chat": {"id": -100500, "type": "supergroup", "title": "Lab"}, "message_id": 9, "date": 1,
            "user": {"id": 2, "is_bot": False, "first_name": "U"},
            "old_reaction": [], "new_reaction": [{"type": "emoji", "emoji": "👍"}],
        }},
        {"update_id": 5, "my_chat_member": {
            "chat": {"id": -100500, "type": "supergroup", "title": "Lab"},
            "from": {"id": 2, "is_bot": False, "first_name": "U"}, "date": 1,
            "old_chat_member": {"status": "left", "user": {"id": 1000, "is_bot": True, "first_name": "Grok"}},
            "new_chat_member": {"status": "member", "user": {"id": 1000, "is_bot": True, "first_name": "Grok"}},
        }},
        {"update_id": 6, "chat_member": {
            "chat": {"id": -100500, "type": "supergroup", "title": "Lab"},
            "from": {"id": 2, "is_bot": False, "first_name": "U"}, "date": 1,
            "old_chat_member": {"status": "left", "user": {"id": 8, "is_bot": False, "first_name": "N"}},
            "new_chat_member": {"status": "member", "user": {"id": 8, "is_bot": False, "first_name": "N"}},
        }},
        {"update_id": 7, "business_connection": {
            "id": "bc1", "user": {"id": 1, "is_bot": False, "first_name": "Owner"},
            "user_chat_id": 1, "date": 1, "can_reply": True, "is_enabled": True,
        }},
        {"update_id": 8, "business_message": {
            "message_id": 8, "date": 1, "business_connection_id": "bc1",
            "chat": {"id": 9, "type": "private", "first_name": "Pat"},
            "from": {"id": 9, "is_bot": False, "first_name": "Pat"}, "text": "business hello",
        }},
    ]
    for update in updates:
        await service.ingest(update)

    first = await service.list_updates(None, 3, None)
    assert [item["update_id"] for item in first["updates"]] == [1, 2, 3]
    assert first["next_cursor"] == str(first["updates"][-1]["cursor"])
    second = await service.list_updates(first["next_cursor"], 3, None)
    third = await service.list_updates(second["next_cursor"], 3, None)
    seen = [item["update_id"] for item in first["updates"] + second["updates"] + third["updates"]]
    assert seen == [1, 2, 3, 4, 5, 6, 7, 8]
    assert "next_cursor" not in third
    kinds = {item["kind"] for item in first["updates"] + second["updates"] + third["updates"]}
    assert kinds == {
        "message", "edited_message", "channel_post", "message_reaction",
        "my_chat_member", "chat_member", "business_connection", "business_message",
    }
    dm = await service.read_messages("2", None, 1)
    assert dm["messages"][0]["text"] == "dm edited"
    assert dm["next_cursor"]
    older = await service.read_messages("2", dm["next_cursor"], 10)
    assert [item["text"] for item in older["messages"]] == ["dm hello"]
    assert "next_cursor" not in older
    assert (await service.list_updates("nope", 10, None)).code == "INVALID_CURSOR"


async def test_draft_then_confirm_discards_changes_expiry_and_reuse():
    service, api, clock = make_service(allow="42")
    draft = await service.prepare_send("42", "hello", 9, "plain")
    assert draft["sent"] is False and api.sent == []
    draft_id = draft["draft"]["draft_id"]
    changed = await service.commit("send", draft_id, "42", "hello!", "plain", 9, None, "accepted")
    assert isinstance(changed, ToolFailure) and changed.code == "INVALID_INPUT"
    assert api.sent == []
    fresh = await service.prepare_send("42", "hello", 9, "plain")
    sent = await service.commit("send", fresh["draft"]["draft_id"], "42", "hello", "plain", 9, None, "accepted")
    assert sent["sent"] is True
    reused = await service.commit("send", fresh["draft"]["draft_id"], "42", "hello", "plain", 9, None, "accepted")
    assert reused.code == "INVALID_INPUT"

    html = await service.prepare_send("@ada", "later", None, "html")
    sent_html = await service.commit(
        "send", html["draft"]["draft_id"], "@ada", "later", "html", None, None, "accepted",
    )
    assert sent_html["sent"] is True
    assert api.sent[0]["reply_to"] == 9 and api.sent[0]["parse_mode"] is None
    assert api.sent[1]["text"] == "later" and api.sent[1]["parse_mode"] == "HTML"

    clock[0] = 0
    stale = await service.prepare_send("@ada", "stale", None, "html")
    clock[0] = 10 * 60 + 1
    expired = await service.commit(
        "send", stale["draft"]["draft_id"], "@ada", "stale", "html", None, None, "accepted",
    )
    assert expired.code == "INVALID_INPUT"
    assert [item["text"] for item in api.sent] == ["hello", "later"]


async def test_allowlist_blocks_chats_that_are_not_listed():
    service, api, _clock = make_service(allow="42,@ada")
    allowed = await service.prepare_send("42", "yes", None, "plain")
    assert allowed["sent"] is False
    named = await service.prepare_send("@ada", "also", None, "plain")
    assert named["draft"]["chat_id"] == 42
    blocked = await service.prepare_send("-100500", "no", None, "plain")
    assert isinstance(blocked, ToolFailure) and blocked.code == "FORBIDDEN"
    await service.commit(
        "send", allowed["draft"]["draft_id"], "42", "yes", "plain", None, None, "accepted",
    )
    assert [item["chat_id"] for item in api.sent] == [42]

    empty, _api, _clock = make_service(allow="")
    refused = await empty.prepare_send("42", "no", None, "plain")
    assert isinstance(refused, ToolFailure) and "TELEGRAM_SEND_ALLOWLIST" in refused.message


async def test_hourly_rate_limit_stops_the_third_send():
    service, api, _clock = make_service(max_sends=2)
    ids = []
    for word in ("one", "two", "three"):
        draft = await service.prepare_send("42", word, None, "plain")
        ids.append(draft["draft"]["draft_id"])
    assert (await service.commit("send", ids[0], "42", "one", "plain", None, None, "accepted"))["sent"]
    assert (await service.commit("send", ids[1], "42", "two", "plain", None, None, "accepted"))["sent"]
    limited = await service.commit("send", ids[2], "42", "three", "plain", None, None, "accepted")
    assert limited.code == "WRITE_LIMIT" and limited.retry_after_seconds > 0
    assert [item["text"] for item in api.sent] == ["one", "two"]


async def test_declined_prompt_and_required_prompt_do_not_send():
    service, api, _clock = make_service(confirm=True)
    draft = await service.prepare_send("42", "hello", None, "plain")
    draft_id = draft["draft"]["draft_id"]
    missing = await service.commit("send", draft_id, "42", "hello", "plain", None, None, "none")
    assert missing.code == "FORBIDDEN" and api.sent == []
    declined = await service.commit("send", draft_id, "42", "hello", "plain", None, None, "declined")
    assert declined.code == "DECLINED"
    assert (await service.commit("send", draft_id, "42", "hello", "plain", None, None, "accepted")).code == "INVALID_INPUT"
    assert api.sent == []


async def test_edit_uses_the_same_draft_confirmation():
    service, api, _clock = make_service()
    draft = await service.prepare_edit("42", 15, "revised", "plain")
    assert api.sent == []
    changed = await service.commit("edit", draft["draft"]["draft_id"], "42", "other", "plain", None, 15, "accepted")
    assert changed.code == "INVALID_INPUT"
    again = await service.prepare_edit("42", 15, "revised", "plain")
    sent = await service.commit("edit", again["draft"]["draft_id"], "42", "revised", "plain", None, 15, "accepted")
    assert sent["sent"] is True and api.sent[0]["method"] == "edit" and api.sent[0]["message_id"] == 15


async def test_writes_off_refuses_and_hides_the_tools():
    service, api, _clock = make_service(writes=False)
    refused = await service.prepare_send("42", "hi", None, "plain")
    assert isinstance(refused, ToolFailure) and api.sent == []
    names = [tool.name for tool in build_server(service)._tool_manager.list_tools()]
    assert names == ["get_me", "list_chats", "list_updates", "read_messages", "get_chat_info"]
    writing, _api, _clock = make_service(writes=True)
    write_names = [tool.name for tool in build_server(writing)._tool_manager.list_tools()]
    assert write_names[-2:] == ["send_message", "edit_message"]


async def test_token_is_redacted_from_errors_and_logs(caplog):
    assert TOKEN not in redact(f"see https://api.telegram.org/bot{TOKEN}/getMe", [TOKEN])
    assert "AA" not in redact(f"bot{TOKEN}", [])
    record = logging.LogRecord("test", logging.ERROR, __file__, 1, "boom %s", (f"bot{TOKEN}/getMe",), None)
    try:
        raise RuntimeError(f"url bot{TOKEN}/sendMessage")
    except RuntimeError:
        record.exc_info = sys.exc_info()
    assert RedactFilter([TOKEN]).filter(record)
    assert TOKEN not in record.getMessage()
    assert TOKEN not in (record.exc_text or "")

    service, api, _clock = make_service()
    api.fail_send = f"rejected bot{TOKEN}/sendMessage and the words secret phrase"
    draft = await service.prepare_send("42", "secret phrase", None, "plain")
    failed = await service.commit("send", draft["draft"]["draft_id"], "42", "secret phrase", "plain", None, None, "accepted")
    assert failed.code == "TELEGRAM"
    assert TOKEN not in failed.message

    caplog.set_level(logging.DEBUG, logger="telegram_bot_mcp")
    await service.ingest(text_message(1, 2, 2, "secret phrase from a stranger"))
    assert "secret phrase" not in caplog.text
    assert TOKEN not in caplog.text


async def test_bot_api_errors_do_not_include_the_token_or_the_url():
    api = BotApi(TOKEN, "http://127.0.0.1:1", timeout=2)
    with pytest.raises(BotApiError) as caught:
        await api.get_me()
    assert TOKEN not in str(caught.value)
    assert "/bot" not in str(caught.value)
    await api.aclose()


async def test_tool_call_sends_only_on_the_second_call():
    service, api, _clock = make_service(writes=True, confirm=False)
    server = build_server(service)
    context = Context(mcp_server=server)
    draft = payload_of(await server.call_tool("send_message", {"chat": "42", "text": "hello"}, context))
    assert draft["sent"] is False and api.sent == []
    sent = payload_of(await server.call_tool(
        "send_message",
        {"chat": "42", "text": "hello", "draft_id": draft["draft"]["draft_id"]},
        context,
    ))
    assert sent["sent"] is True and api.sent[0]["text"] == "hello"

    strict, strict_api, _clock = make_service(writes=True, confirm=True)
    strict_server = build_server(strict)
    held = payload_of(await strict_server.call_tool(
        "send_message", {"chat": "42", "text": "wait"}, Context(mcp_server=strict_server),
    ))
    blocked = await strict_server.call_tool(
        "send_message",
        {"chat": "42", "text": "wait", "draft_id": held["draft"]["draft_id"]},
        Context(mcp_server=strict_server),
    )
    assert blocked.is_error and "confirmation prompt" in blocked.content[0].text
    assert strict_api.sent == []


def test_form_support_and_prompt_decisions():
    assert form_supported(None) is False
    assert form_supported(ClientCapabilities()) is False
    assert form_supported(ClientCapabilities(elicitation=ElicitationCapability())) is True
    assert form_supported(ClientCapabilities(
        elicitation=ElicitationCapability(form=FormElicitationCapability()),
    )) is True

    class Confirm(BaseModel):
        send: bool = True

    assert outcome_decision("none") == "none"
    assert outcome_decision(Confirm(send=True)) == "accepted"
    assert outcome_decision(Confirm(send=False)) == "declined"


def test_config_repr_and_launcher_hide_the_token(monkeypatch):
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", TOKEN)
    monkeypatch.setenv("TELEGRAM_OWNER_ID", "")
    config = Config.from_env()
    assert TOKEN not in repr(config)
    spec = importlib.util.spec_from_file_location("telegram_bot_start", ROOT / "bin" / "start.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", TOKEN)
    monkeypatch.setenv("OTHER_COPY", f"prefix-{TOKEN}-suffix")
    monkeypatch.setenv("PATH", "/usr/bin")
    cleaned = module.install_env([TOKEN])
    assert "TELEGRAM_BOT_TOKEN" not in cleaned
    assert "OTHER_COPY" not in cleaned
    assert cleaned["PATH"] == "/usr/bin"


async def test_zero_send_budget_is_a_write_limit_not_an_error():
    service, api, _clock = make_service(max_sends=0)
    draft = await service.prepare_send("42", "hello", None, "plain")
    draft_id = draft["draft"]["draft_id"]
    assert service.prompt_for("send", draft_id, "42", "hello", "plain", None, None) is None
    limited = await service.commit("send", draft_id, "42", "hello", "plain", None, None, "accepted")
    assert limited.code == "WRITE_LIMIT" and limited.retry_after_seconds > 0
    assert api.sent == []


async def test_reaction_counts_keep_the_totals():
    service, _api, _clock = make_service()
    await service.ensure_ready()
    await service.ingest({
        "update_id": 1,
        "message_reaction_count": {
            "chat": {"id": 5, "type": "supergroup", "title": "Lab"},
            "message_id": 3,
            "date": 1,
            "reactions": [
                {"type": {"type": "emoji", "emoji": "👍"}, "total_count": 4},
                {"type": {"type": "custom_emoji", "custom_emoji_id": "123"}, "total_count": 1},
            ],
        },
    })
    item = (await service.list_updates(None, 10, None))["updates"][0]
    assert item["kind"] == "message_reaction_count"
    assert item["text"] == "👍 4 123 1"
    assert item["payload"]["reactions"] == [
        {"type": "emoji", "emoji": "👍", "total_count": 4},
        {"type": "custom_emoji", "emoji": "123", "total_count": 1},
    ]


async def test_chat_cursor_does_not_repeat_a_rounded_timestamp():
    service, _api, _clock = make_service()
    await service.ensure_ready()
    store = service.store
    store.remember_chat(service.bot_id, 1, "Newer", "private", "new", True)
    store.remember_chat(service.bot_id, 2, "Older", "private", "old", True)
    store._exec("UPDATE chats SET last_seen=? WHERE chat_id=?", (1700000001.1234567, 1))
    store._exec("UPDATE chats SET last_seen=? WHERE chat_id=?", (1700000000.0, 2))
    first = await service.list_chats(None, 1)
    assert [chat["chat_id"] for chat in first["chats"]] == [1]
    second = await service.list_chats(first["next_cursor"], 1)
    assert [chat["chat_id"] for chat in second["chats"]] == [2]


async def test_a_database_stays_bound_to_the_first_bot():
    service, api, _clock = make_service()
    await service.ensure_ready()
    await service.ingest(text_message(1, 1, 42, "hello"))
    service.store.set_meta(f"update_offset:{service.bot_id}", "9")
    api.me = {"id": 2000, "is_bot": True, "first_name": "Other", "username": "other_bot"}
    seen: list[int] = []

    async def get_updates(offset, timeout, allowed_updates):
        seen.append(offset)
        return []

    api.get_updates = get_updates
    other = Service(service.config, api, service.store, now=lambda: 1000.0)
    refused = await other.get_me()
    assert isinstance(refused, ToolFailure) and refused.code == "FORBIDDEN"
    assert "database" in refused.message.lower()
    await other.poll_forever()
    assert seen == []
    assert service.store.get_meta("update_offset:2000") is None
    kept = await service.list_updates(None, 10, None)
    assert kept["updates"][0]["text"] == "hello"


def test_an_older_update_table_is_kept_for_its_bot(tmp_path):
    path = tmp_path / "old.sqlite3"
    db = sqlite3.connect(path)
    db.executescript(
        """
        CREATE TABLE tg_updates (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            update_id INTEGER NOT NULL UNIQUE,
            kind TEXT NOT NULL,
            chat_id INTEGER,
            message_id INTEGER,
            user_id INTEGER,
            from_owner INTEGER NOT NULL DEFAULT 0,
            is_command INTEGER NOT NULL DEFAULT 0,
            ignored_command INTEGER NOT NULL DEFAULT 0,
            text TEXT,
            payload TEXT NOT NULL,
            ts REAL NOT NULL
        );
        INSERT INTO tg_updates(update_id, kind, chat_id, text, payload, ts)
        VALUES (4, 'message', 7, 'old hello', '{}', 1);
        CREATE TABLE tg_meta(key TEXT PRIMARY KEY, value TEXT NOT NULL);
        INSERT INTO tg_meta(key, value) VALUES ('bot_id', '1000');
        """
    )
    db.close()
    store = PluginStore(str(path))
    kept, _cursor = store.list_updates(1000, 0, 10, None)
    other, _cursor = store.list_updates(2000, 0, 10, None)
    assert [item["text"] for item in kept] == ["old hello"]
    assert other == []


def test_allowlist_star_matches_any_chat():
    allow = Allowlist.parse("*, @Ada")
    assert allow.refusal(99, None) is None


def test_human_confirmation_is_on_unless_turned_off(monkeypatch):
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", TOKEN)
    monkeypatch.delenv("TELEGRAM_REQUIRE_HUMAN_CONFIRM", raising=False)
    assert Config.from_env().require_human_confirm is True
    monkeypatch.setenv("TELEGRAM_REQUIRE_HUMAN_CONFIRM", "${TELEGRAM_REQUIRE_HUMAN_CONFIRM}")
    assert Config.from_env().require_human_confirm is True
    monkeypatch.setenv("TELEGRAM_REQUIRE_HUMAN_CONFIRM", "1")
    assert Config.from_env().require_human_confirm is True
    monkeypatch.setenv("TELEGRAM_REQUIRE_HUMAN_CONFIRM", "0")
    assert Config.from_env().require_human_confirm is False


async def test_polling_conflict_names_the_shared_token(caplog):
    api = FakeApi()

    async def conflict(offset, timeout, allowed_updates):
        raise BotApiError("Telegram getUpdates failed: Conflict: terminated by other getUpdates request")

    api.get_updates = conflict
    service, _api, _clock = make_service(api=api)
    pauses: list[float] = []

    async def pause(seconds):
        pauses.append(seconds)
        service.stop()

    service._sleep = pause
    with caplog.at_level(logging.ERROR, logger="telegram_bot_mcp"):
        await service.poll_forever()
    assert pauses == [30]
    assert "its own bot token" in caplog.text
