"""Entry point: `python -m grokbot`."""
from __future__ import annotations

import asyncio
import logging
import secrets
import signal

from .agent import AgentServer, AgentTools, WebhookNotifier
from .config import Settings
from .grok import GrokClient
from .hub import BotHub
from .manager import build_manager, enable_bot_management
from .storage import Storage

log = logging.getLogger("grokbot")


async def run(settings: Settings) -> None:
    storage = Storage(settings.db_path)
    grok = GrokClient(settings.xai_api_key, settings.grok_model, settings.grok_base_url)
    hub = BotHub(settings, storage, grok)
    if settings.webhook_url:
        hub.events = WebhookNotifier(settings)
        log.info("posting messages that need a reply to the webhook (max %s/hour)", settings.webhook_max_per_hour)
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, stop.set)
        except NotImplementedError:  # Windows
            pass

    if not settings.xai_api_key:
        log.warning("XAI_API_KEY is not set: owners must use /setkey before Grok drafts work.")

    # Self-hosted bot (also allowed alongside managed mode).
    if settings.bot_token:
        bot_id, username = await hub.probe(settings.bot_token)
        rec = storage.upsert_bot(bot_id, settings.bot_token, username, settings.owner_id, managed=False,
                                 claim_code=secrets.token_urlsafe(12))
        if settings.owner_id and rec.owner_id != settings.owner_id:
            storage.set_owner(bot_id, settings.owner_id)
            rec = storage.get_bot(bot_id)
        if rec.owner_id is None:
            log.warning("No owner yet. To claim @%s open: https://t.me/%s?start=%s", username, username,
                        rec.claim_code)
        else:
            log.info("@%s owner is %s", username, rec.owner_id)
        await hub.start_worker(rec)

    manager_task = None
    if settings.mode == "managed":
        for rec in storage.list_bots(managed=True):
            if rec.enabled:
                try:
                    await hub.start_worker(rec)
                except Exception:
                    log.exception("failed to start @%s", rec.username)
        dp, mbot = build_manager(hub, settings.manager_bot_token)
        me = await mbot.get_me()
        await enable_bot_management(mbot)
        log.info("manager bot @%s is running. Users create bots at https://t.me/%s", me.username, me.username)
        manager_task = asyncio.create_task(dp.start_polling(mbot, handle_signals=False))

    agent_server = None
    if settings.agent_api_port:
        agent_server = AgentServer(settings, AgentTools(settings, storage, hub))
        await agent_server.start()

    await stop.wait()
    log.info("shutting down…")
    if manager_task:
        await dp.stop_polling()
        await manager_task
    if agent_server:
        await agent_server.stop()
    await hub.stop_all()
    if hub.events:
        await hub.events.close()


def main() -> None:
    settings = Settings.from_env()
    logging.basicConfig(level=settings.log_level, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    asyncio.run(run(settings))


if __name__ == "__main__":
    main()
