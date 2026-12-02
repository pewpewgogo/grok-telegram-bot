"""Entry point: `python -m telegram_bot_mcp`. Speaks MCP on stdin and stdout."""
from __future__ import annotations

import asyncio
import contextlib
import logging
import sys

from .api import BotApi
from .config import Config
from .redact import install_redact_filter
from .server import build_server
from .service import Service
from .store import PluginStore


async def _run(config: Config) -> None:
    api = BotApi(config.token, config.api_base, timeout=config.poll_timeout + 15)
    store = PluginStore(config.db_path)
    service = Service(config, api, store)
    server = build_server(service)
    poller = asyncio.create_task(service.poll_forever(), name="telegram-bot-poll")
    try:
        await server.run_stdio_async()
    finally:
        service.stop()
        poller.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await poller
        await api.aclose()


def main() -> None:
    config = Config.from_env()
    logging.basicConfig(
        level=config.log_level,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
        stream=sys.stderr,
    )
    install_redact_filter([config.token])
    try:
        asyncio.run(_run(config))
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
