"""Thin async client for the xAI Grok chat completions API (OpenAI-compatible)."""
from __future__ import annotations

import logging

import aiohttp

log = logging.getLogger(__name__)


class GrokError(RuntimeError):
    pass


class GrokClient:
    def __init__(self, api_key: str | None, model: str = "grok-4",
                 base_url: str = "https://api.x.ai/v1", timeout: float = 90):
        self.api_key = api_key
        self.model = model
        self.base_url = base_url.rstrip("/")
        self.timeout = aiohttp.ClientTimeout(total=timeout)

    async def chat(self, messages: list[dict], api_key: str | None = None, temperature: float = 0.7) -> str:
        key = api_key or self.api_key
        if not key:
            raise GrokError("No xAI API key configured (set XAI_API_KEY or use /setkey).")
        payload = {"model": self.model, "messages": messages, "temperature": temperature}
        headers = {"Authorization": f"Bearer {key}", "Content-Type": "application/json"}
        try:
            async with aiohttp.ClientSession(timeout=self.timeout) as session:
                async with session.post(f"{self.base_url}/chat/completions", json=payload, headers=headers) as r:
                    data = await r.json(content_type=None)
                    if r.status != 200:
                        msg = data.get("error") if isinstance(data, dict) else data
                        raise GrokError(f"Grok API HTTP {r.status}: {msg}")
        except aiohttp.ClientError as e:
            raise GrokError(f"Grok API request failed: {e}") from e
        try:
            return (data["choices"][0]["message"]["content"] or "").strip()
        except (KeyError, IndexError, TypeError) as e:
            raise GrokError(f"Unexpected Grok response: {data!r}") from e
