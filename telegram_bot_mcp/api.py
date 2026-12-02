"""Telegram Bot API client. Errors never include the bot token or the request URL."""
from __future__ import annotations

from typing import Any

import httpx

from .redact import redact

ALLOWED_UPDATES = [
    "message",
    "edited_message",
    "channel_post",
    "edited_channel_post",
    "message_reaction",
    "message_reaction_count",
    "my_chat_member",
    "chat_member",
    "business_connection",
    "business_message",
    "edited_business_message",
    "deleted_business_messages",
]


class BotApiError(RuntimeError):
    pass


class BotApi:
    def __init__(self, token: str, base_url: str, timeout: float):
        self._token = token
        self._base = base_url.rstrip("/")
        self._client = httpx.AsyncClient(timeout=httpx.Timeout(timeout))

    async def aclose(self) -> None:
        await self._client.aclose()

    async def _call(self, method: str, payload: dict[str, Any]) -> Any:
        url = f"{self._base}/bot{self._token}/{method}"
        try:
            response = await self._client.post(url, json=payload)
        except httpx.HTTPError as exc:
            raise BotApiError(f"Telegram {method} request failed ({type(exc).__name__})") from None
        try:
            data = response.json()
        except Exception:
            raise BotApiError(f"Telegram {method} returned HTTP {response.status_code}") from None
        if not isinstance(data, dict) or not data.get("ok"):
            description = data.get("description") if isinstance(data, dict) else ""
            message = redact(f"Telegram {method} failed: {description}", [self._token])
            raise BotApiError(message)
        return data.get("result")

    async def get_me(self) -> dict[str, Any]:
        result = await self._call("getMe", {})
        if not isinstance(result, dict):
            raise BotApiError("Telegram getMe returned an unexpected result")
        return result

    async def get_updates(self, offset: int, timeout: int, allowed_updates: list[str]) -> list[dict[str, Any]]:
        result = await self._call(
            "getUpdates",
            {"offset": offset, "timeout": timeout, "allowed_updates": allowed_updates},
        )
        if not isinstance(result, list):
            raise BotApiError("Telegram getUpdates returned an unexpected result")
        return [item for item in result if isinstance(item, dict)]

    async def get_chat(self, chat_id: str | int) -> dict[str, Any]:
        result = await self._call("getChat", {"chat_id": chat_id})
        if not isinstance(result, dict):
            raise BotApiError("Telegram getChat returned an unexpected result")
        return result

    async def send_message(
        self,
        chat_id: str | int,
        text: str,
        *,
        reply_to: int | None = None,
        parse_mode: str | None = None,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {"chat_id": chat_id, "text": text}
        if parse_mode:
            payload["parse_mode"] = parse_mode
        if reply_to is not None:
            payload["reply_parameters"] = {"message_id": reply_to, "allow_sending_without_reply": True}
        result = await self._call("sendMessage", payload)
        if not isinstance(result, dict):
            raise BotApiError("Telegram sendMessage returned an unexpected result")
        return result

    async def edit_message_text(
        self,
        chat_id: str | int,
        message_id: int,
        text: str,
        *,
        parse_mode: str | None = None,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = {"chat_id": chat_id, "message_id": message_id, "text": text}
        if parse_mode:
            payload["parse_mode"] = parse_mode
        result = await self._call("editMessageText", payload)
        if not isinstance(result, dict):
            raise BotApiError("Telegram editMessageText returned an unexpected result")
        return result
