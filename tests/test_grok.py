import pytest
from aiohttp import web

from grokbot.grok import GrokClient, GrokError


async def test_grok_client_against_fake_server(aiohttp_unused_port=None):
    seen = {}

    async def handler(request):
        seen["auth"] = request.headers["Authorization"]
        seen["body"] = await request.json()
        return web.json_response({"choices": [{"message": {"content": "  hi there  "}}]})

    app = web.Application()
    app.router.add_post("/v1/chat/completions", handler)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    port = site._server.sockets[0].getsockname()[1]
    try:
        c = GrokClient("k1", "grok-4", f"http://127.0.0.1:{port}/v1")
        assert await c.chat([{"role": "user", "content": "x"}]) == "hi there"
        assert seen["auth"] == "Bearer k1" and seen["body"]["model"] == "grok-4"
        assert await c.chat([], api_key="k2") == "hi there" and seen["auth"] == "Bearer k2"
    finally:
        await runner.cleanup()


async def test_grok_without_key():
    with pytest.raises(GrokError):
        await GrokClient(None).chat([])
