"""Starts/stops workers (one per registered bot token)."""
from __future__ import annotations

import logging

from aiogram import Bot

from .config import Settings
from .grok import GrokClient
from .storage import BotRecord, Storage
from .worker import Worker, WorkerContext

log = logging.getLogger(__name__)


class BotHub:
    def __init__(self, settings: Settings, storage: Storage, grok: GrokClient, bot_kwargs: dict | None = None):
        self.settings = settings
        self.storage = storage
        self.grok = grok
        self.bot_kwargs = bot_kwargs or {}
        self.workers: dict[int, Worker] = {}
        self.events = None  # agent.WebhookNotifier when WEBHOOK_URL is set

    @staticmethod
    async def probe(token: str, **bot_kwargs) -> tuple[int, str]:
        """Validate a token with getMe. Returns (bot_id, username)."""
        bot = Bot(token, **bot_kwargs)
        try:
            me = await bot.get_me()
            return me.id, me.username or ""
        finally:
            await bot.session.close()

    async def start_worker(self, rec: BotRecord) -> Worker:
        await self.stop_worker(rec.bot_id)
        ctx = WorkerContext(self.settings, self.storage, self.grok, rec.bot_id, events=self.events)
        w = Worker.create(ctx, rec.token, **self.bot_kwargs)
        await w.start()
        self.workers[rec.bot_id] = w
        log.info("worker started for @%s (%s), owner=%s", rec.username, rec.bot_id, rec.owner_id)
        return w

    async def stop_worker(self, bot_id: int) -> None:
        w = self.workers.pop(bot_id, None)
        if w:
            await w.stop()
            log.info("worker stopped for %s", bot_id)

    async def stop_all(self) -> None:
        for bot_id in list(self.workers):
            await self.stop_worker(bot_id)
