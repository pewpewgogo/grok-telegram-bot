"""Launch the plugin over stdio and ask it for tools/list.

The first run installs dependencies into .plugin-deps. A local fake Bot API stands in for Telegram.
"""
from __future__ import annotations

import json
import os
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from mcp import ClientSession
from mcp.client.stdio import StdioServerParameters, stdio_client
from mcp_types import ElicitResult, InputRequiredResult

TOKEN = "123456789:" + ("B" * 35)
ROOT = Path(__file__).resolve().parents[1]
READ_TOOLS = ["get_me", "list_chats", "list_updates", "read_messages", "get_chat_info"]


class _Handler(BaseHTTPRequestHandler):
    methods: list[str] = []

    def do_POST(self):  # noqa: N802
        length = int(self.headers.get("Content-Length") or 0)
        self.rfile.read(length)
        _Handler.methods.append(self.path.rsplit("/", 1)[-1])
        if self.path.endswith("/getMe"):
            body = {"ok": True, "result": {"id": 1000, "is_bot": True, "first_name": "Grok", "username": "grok_bot"}}
        elif self.path.endswith("/getUpdates"):
            body = {"ok": True, "result": []}
        elif self.path.endswith("/getChat"):
            body = {"ok": True, "result": {"id": 42, "type": "private", "first_name": "Ada", "username": "ada"}}
        elif self.path.endswith("/sendMessage"):
            body = {"ok": True, "result": {"message_id": 7, "chat": {"id": 42, "type": "private"}, "text": "ok"}}
        else:
            body = {"ok": False, "description": "unsupported"}
        raw = json.dumps(body).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def log_message(self, fmt, *args):
        return


def _serve() -> tuple[ThreadingHTTPServer, str]:
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    port = server.server_address[1]
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server, f"http://127.0.0.1:{port}"


def _env(base: str, **extra: str) -> dict[str, str]:
    env = os.environ.copy()
    env.update({
        "TELEGRAM_BOT_TOKEN": TOKEN,
        "TELEGRAM_API_BASE": base,
        "TELEGRAM_OWNER_ID": "1",
        "TELEGRAM_SEND_ALLOWLIST": "42",
        "TELEGRAM_MAX_SENDS_PER_HOUR": "20",
        "TELEGRAM_REQUIRE_HUMAN_CONFIRM": "1",
    })
    env.pop("TELEGRAM_MCP_SKIP_INSTALL", None)
    env.update(extra)
    return env


async def _call(session: ClientSession, name: str, arguments: dict, prompts: list[str]):
    result = await session.call_tool(name, arguments, allow_input_required=True)
    if isinstance(result, InputRequiredResult):
        responses = {}
        for key, request in (result.input_requests or {}).items():
            message = getattr(request, "message", None)
            params = getattr(request, "params", None)
            if message is None and params is not None:
                message = getattr(params, "message", None)
            prompts.append(message or "")
            responses[key] = ElicitResult(action="accept", content={"send": True})
        result = await session.call_tool(
            name,
            arguments,
            input_responses=responses,
            request_state=result.request_state,
            allow_input_required=True,
        )
    return result


async def test_clean_launch_lists_tools_and_confirms_before_sending(tmp_path):
    _Handler.methods = []
    http, base = _serve()
    prompts: list[str] = []

    async def accept(_context, params):
        prompts.append(getattr(params, "message", "") or "")
        return ElicitResult(action="accept", content={"send": True})

    try:
        err_path = tmp_path / "stderr.txt"
        with err_path.open("w", encoding="utf-8") as err:
            async with stdio_client(StdioServerParameters(
                command=sys.executable,
                args=[str(ROOT / "bin" / "start.py")],
                env=_env(base, TELEGRAM_ENABLE_WRITES="0", TELEGRAM_DB_PATH=str(tmp_path / "off.sqlite3")),
                cwd=ROOT,
            ), errlog=err) as (read, write):
                async with ClientSession(read, write, read_timeout_seconds=180) as session:
                    await session.initialize()
                    listed = await session.list_tools()
                    names = [tool.name for tool in listed.tools]
                    assert names == READ_TOOLS
                    me = await session.call_tool("get_me", {})
                    assert me.is_error is False
                    body = json.loads(me.content[0].text)
                    assert body["username"] == "grok_bot" and body["owner_id"] == 1
                    assert TOKEN not in me.content[0].text

            async with stdio_client(StdioServerParameters(
                command=sys.executable,
                args=[str(ROOT / "bin" / "start.py")],
                env=_env(
                    base,
                    TELEGRAM_ENABLE_WRITES="1",
                    TELEGRAM_DB_PATH=str(tmp_path / "on.sqlite3"),
                ),
                cwd=ROOT,
            ), errlog=err) as (read, write):
                async with ClientSession(
                    read, write, read_timeout_seconds=60, elicitation_callback=accept,
                ) as session:
                    await session.initialize()
                    listed = await session.list_tools()
                    names = [tool.name for tool in listed.tools]
                    assert names == READ_TOOLS + ["send_message", "edit_message"]
                    draft = await session.call_tool("send_message", {"chat": "42", "text": "hello there"})
                    draft_body = json.loads(draft.content[0].text)
                    assert draft_body["sent"] is False
                    assert "sendMessage" not in _Handler.methods
                    sent = await _call(session, "send_message", {
                        "chat": "42",
                        "text": "hello there",
                        "draft_id": draft_body["draft"]["draft_id"],
                    }, prompts)
                    sent_body = json.loads(sent.content[0].text)
                    assert sent_body["sent"] is True
                    assert _Handler.methods.count("sendMessage") == 1
                    assert any("hello there" in prompt for prompt in prompts)
        err_text = err_path.read_text(encoding="utf-8")
        assert TOKEN not in err_text
        assert "hello there" not in err_text
    finally:
        http.shutdown()
