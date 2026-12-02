"""Webhook events and agent tools (MCP + JSON) against the real worker, offline."""
from __future__ import annotations

import asyncio
import json

import pytest
from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer

from grokbot.agent import AgentServer, AgentTools, WebhookNotifier
from grokbot.config import Settings
from grokbot.hub import BotHub
from grokbot.storage import Storage
from test_bot import BOT_ID, GROUP, OWNER, STRANGER, FakeGrok, FakeSession, cb_update, feed, msg_update

TOKEN = "t" * 32
BOT_TOKEN = "123456:" + "a" * 35


class CapturingNotifier(WebhookNotifier):
    def __init__(self, settings):
        super().__init__(settings)
        self.payloads: list[dict] = []

    async def post(self, payload):
        self.payloads.append(payload)
        return True


async def make(**kw):
    settings = Settings(bot_token="x", owner_id=OWNER, db_path=":memory:", webhook_url="https://hook.example/x",
                        agent_api_port=1, agent_api_token=TOKEN, **kw)
    storage = Storage(":memory:")
    rec = storage.upsert_bot(BOT_ID, BOT_TOKEN, "my_grok_bot", OWNER, managed=False)
    session = FakeSession()
    hub = BotHub(settings, storage, FakeGrok(), bot_kwargs={"session": session})
    hub.events = CapturingNotifier(settings)
    w = await hub.start_worker(rec)
    await w.stop()  # we feed updates by hand; no polling
    return hub, w, session, storage


async def drain(hub):
    await asyncio.sleep(0)
    if hub.events._tasks:
        await asyncio.wait(hub.events._tasks)


@pytest.fixture
async def setup():
    return await make()


@pytest.fixture
async def client(setup):
    hub, w, s, st = setup
    srv = AgentServer(hub.settings, AgentTools(hub.settings, st, hub))
    c = TestClient(TestServer(srv.app))
    await c.start_server()
    yield c
    await c.close()


AUTH = {"Authorization": f"Bearer {TOKEN}"}


async def mcp(c, method, params=None, mid=1):
    r = await c.post("/mcp", json={"jsonrpc": "2.0", "id": mid, "method": method, "params": params or {}},
                     headers=AUTH)
    assert r.status == 200
    return (await r.json())["result"]


async def call(c, name, **args):
    res = await mcp(c, "tools/call", {"name": name, "arguments": args})
    return res


# ---------------- webhook -------------------------------------------------
async def test_webhook_posts_only_messages_that_need_a_reply(setup):
    hub, w, s, st = setup
    await feed(w, msg_update(STRANGER, STRANGER, "hello bot"))
    await feed(w, msg_update(STRANGER, GROUP, "just chatting"))                         # not addressed
    await feed(w, msg_update(OWNER, GROUP, "hey @my_grok_bot", entities=[
        {"type": "mention", "offset": 4, "length": 12}]))                               # owner's own message
    await feed(w, msg_update(STRANGER, STRANGER, "/start"))                              # command, ignored
    await drain(hub)
    assert len(hub.events.payloads) == 1
    p = hub.events.payloads[0]
    draft = st.list_pending(BOT_ID)[0]
    assert p["event"] == "reply_needed" and p["draft_id"] == draft.id and p["draft_text"] == draft.text
    assert p["chat"]["id"] == STRANGER and p["sender"]["id"] == STRANGER and p["text"] == "hello bot"
    blob = json.dumps(p)
    assert BOT_TOKEN not in blob and "test-key" not in blob and TOKEN not in blob


async def test_webhook_group_mention(setup):
    hub, w, s, st = setup
    await feed(w, msg_update(STRANGER, GROUP, "hi @my_grok_bot", entities=[
        {"type": "mention", "offset": 3, "length": 12}]))
    await drain(hub)
    assert [p["chat"]["id"] for p in hub.events.payloads] == [GROUP]


async def test_webhook_hourly_cap():
    hub, w, s, st = await make(webhook_max_per_hour=1)
    await feed(w, msg_update(STRANGER, STRANGER, "one"))
    await feed(w, msg_update(STRANGER, STRANGER, "two"))
    await drain(hub)
    assert len(hub.events.payloads) == 1 and hub.events.skipped == 1
    assert len(st.list_pending(BOT_ID)) == 2  # the owner still gets both cards


async def test_managed_bots_not_exposed_without_agent_owners():
    settings = Settings(bot_token="x", db_path=":memory:", agent_api_port=1, agent_api_token=TOKEN)
    assert settings.agent_can_see(OWNER, managed=False)
    assert not settings.agent_can_see(OWNER, managed=True)
    assert not settings.agent_can_see(None, managed=False)
    settings.agent_owners = {OWNER}
    assert settings.agent_can_see(OWNER, managed=True) and not settings.agent_can_see(STRANGER, managed=False)


async def test_webhook_text_format_and_headers():
    got = []

    async def receive(request):
        got.append((dict(request.headers), await request.json()))
        return web.Response(status=204)

    app = web.Application()
    app.router.add_post("/hook", receive)
    srv = TestServer(app)
    await srv.start_server()
    try:
        settings = Settings(bot_token="x", webhook_url=str(srv.make_url("/hook")), webhook_format="text",
                            webhook_headers={"Authorization": "Bearer routine"})
        n = WebhookNotifier(settings)
        assert await n.post({"draft_id": 7})
        await n.close()
    finally:
        await srv.close()
    headers, body = got[0]
    assert headers["Authorization"] == "Bearer routine"
    assert json.loads(body["text"]) == {"draft_id": 7}


# ---------------- tools ---------------------------------------------------
async def test_auth_required(client):
    assert (await client.post("/mcp", json={})).status == 401
    assert (await client.post("/mcp", json={}, headers={"Authorization": "Bearer nope"})).status == 401
    assert (await client.get("/healthz")).status == 200


async def test_mcp_handshake_and_tool_list(client):
    init = await mcp(client, "initialize", {"protocolVersion": "2025-06-18"})
    assert init["serverInfo"]["name"] == "grokbot" and "tools" in init["capabilities"]
    r = await client.post("/mcp", json={"jsonrpc": "2.0", "method": "notifications/initialized"}, headers=AUTH)
    assert r.status == 202
    names = [t["name"] for t in (await mcp(client, "tools/list"))["tools"]]
    assert names == ["list_chats", "read_messages", "list_drafts", "update_draft"]  # no confirm_send by default


async def test_read_tools(setup, client):
    hub, w, s, st = setup
    await feed(w, msg_update(STRANGER, STRANGER, "what time is it?"))
    chats = (await call(client, "list_chats"))["structuredContent"]["chats"]
    assert [c["chat_id"] for c in chats] == [STRANGER]
    msgs = (await call(client, "read_messages", chat_id=STRANGER))["structuredContent"]["messages"]
    assert msgs[-1]["text"] == "what time is it?" and msgs[-1]["role"] == "user"
    drafts = (await call(client, "list_drafts"))["structuredContent"]["drafts"]
    assert drafts[0]["chat_id"] == STRANGER and drafts[0]["status"] == "pending" and drafts[0]["text"]
    # the owner's private Grok chat is not readable
    err = await call(client, "read_messages", chat_id=OWNER)
    assert err["isError"]


async def test_update_draft_changes_card_but_sends_nothing(setup, client):
    hub, w, s, st = setup
    await feed(w, msg_update(STRANGER, STRANGER, "hi"))
    pid = st.list_pending(BOT_ID)[0].id
    res = await call(client, "update_draft", draft_id=pid, text="Hello from the agent")
    assert not res["isError"]
    assert st.get_pending(pid).text == "Hello from the agent" and st.get_pending(pid).status == "pending"
    assert s.sent(STRANGER) == []
    # owner still confirms in Telegram
    await feed(w, cb_update(OWNER, f"p:send:{pid}"))
    assert s.sent(STRANGER)[-1].text == "Hello from the agent"


async def test_confirm_send_disabled_by_default(setup, client):
    hub, w, s, st = setup
    await feed(w, msg_update(STRANGER, STRANGER, "hi"))
    pid = st.list_pending(BOT_ID)[0].id
    res = await call(client, "confirm_send", draft_id=pid)
    assert res["isError"] and "disabled" in res["content"][0]["text"]
    r = await client.post("/api/tools/confirm_send", json={"draft_id": pid}, headers=AUTH)
    assert r.status == 400
    assert s.sent(STRANGER) == [] and st.get_pending(pid).status == "pending"


async def test_confirm_send_when_enabled():
    hub, w, s, st = await make(agent_allow_send=True)
    srv = AgentServer(hub.settings, AgentTools(hub.settings, st, hub))
    async with TestClient(TestServer(srv.app)) as c:
        names = [t["name"] for t in (await mcp(c, "tools/list"))["tools"]]
        assert "confirm_send" in names
        await feed(w, msg_update(STRANGER, STRANGER, "hi"))
        pid = st.list_pending(BOT_ID)[0].id
        r = await c.post("/api/tools/confirm_send", json={"draft_id": pid}, headers=AUTH)
        assert r.status == 200 and (await r.json())["status"] == "sent"
        assert len(s.sent(STRANGER)) == 1 and st.get_pending(pid).status == "sent"
        assert any("agent sent draft" in m.text for m in s.sent(OWNER))   # owner is told
        # a second confirm, or the owner pressing Send afterwards, never sends twice
        assert (await call(c, "confirm_send", draft_id=pid))["isError"]
        await feed(w, cb_update(OWNER, f"p:send:{pid}"))
        assert len(s.sent(STRANGER)) == 1


async def test_unknown_draft_and_bot(client):
    assert (await call(client, "update_draft", draft_id=999, text="x"))["isError"]
    assert (await call(client, "list_chats", bot_id=555))["isError"]
    r = await client.get("/api/tools", headers=AUTH)
    assert r.status == 200 and len((await r.json())["tools"]) == 4


def test_api_port_requires_token():
    with pytest.raises(SystemExit):
        Settings(bot_token="x", agent_api_port=8080, agent_api_token="short").validate()
