"""Turn one Bot API update into a row the plugin can store. The raw update is not kept."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable

MESSAGE_KINDS = frozenset({
    "message",
    "edited_message",
    "channel_post",
    "edited_channel_post",
    "business_message",
    "edited_business_message",
})


@dataclass(frozen=True)
class NormalizedUpdate:
    update_id: int
    kind: str
    chat_id: int | None
    message_id: int | None
    user_id: int | None
    text: str | None
    is_command: bool
    command: str | None
    command_args: str | None
    chat_title: str | None
    chat_type: str | None
    chat_username: str | None
    chat_active: bool | None
    payload: dict[str, Any]


def _user(raw: Any) -> dict[str, Any] | None:
    if not isinstance(raw, dict) or not isinstance(raw.get("id"), int):
        return None
    name = " ".join(part for part in (raw.get("first_name"), raw.get("last_name")) if isinstance(part, str) and part)
    brief: dict[str, Any] = {"id": raw["id"], "name": name}
    username = raw.get("username")
    if isinstance(username, str) and username:
        brief["username"] = username
    return brief


def _chat_bits(chat: Any) -> tuple[int | None, str | None, str | None, str | None]:
    if not isinstance(chat, dict) or not isinstance(chat.get("id"), int):
        return None, None, None, None
    chat_type = chat.get("type") if isinstance(chat.get("type"), str) else None
    username = chat.get("username") if isinstance(chat.get("username"), str) else None
    title = chat.get("title") if isinstance(chat.get("title"), str) else None
    if not title:
        names = [chat.get("first_name"), chat.get("last_name")]
        joined = " ".join(part for part in names if isinstance(part, str) and part)
        title = joined or username
    return chat["id"], title, chat_type, username


def _content_kind(message: dict[str, Any]) -> str:
    for key in (
        "photo", "video", "voice", "audio", "document", "sticker", "animation",
        "location", "contact", "poll", "dice", "video_note",
    ):
        if key in message:
            return key
    return "message"


def _message_text(message: dict[str, Any]) -> str:
    text = message.get("text")
    if isinstance(text, str) and text:
        return text
    caption = message.get("caption")
    kind = _content_kind(message)
    if isinstance(caption, str) and caption:
        return f"[{kind}] {caption}"
    return f"[{kind}]"


def _parse_command(text: str | None) -> tuple[bool, str | None, str | None]:
    if not text or not text.startswith("/"):
        return False, None, None
    head, _, rest = text.partition(" ")
    name = head[1:].split("@", 1)[0].lower()
    if not name:
        return False, None, None
    return True, name, rest.strip()


def _from_message(update_id: int, kind: str, message: Any) -> NormalizedUpdate:
    if not isinstance(message, dict):
        message = {}
    chat_id, title, chat_type, username = _chat_bits(message.get("chat"))
    user = _user(message.get("from"))
    text = _message_text(message) if message else None
    is_command, command, args = _parse_command(text if isinstance(message.get("text"), str) else None)
    message_id = message.get("message_id") if isinstance(message.get("message_id"), int) else None
    reply = message.get("reply_to_message")
    reply_id = reply.get("message_id") if isinstance(reply, dict) and isinstance(reply.get("message_id"), int) else None
    payload: dict[str, Any] = {
        "kind": kind,
        "chat": {"id": chat_id, "type": chat_type, "title": title, "username": username},
        "from": user,
        "message_id": message_id,
        "text": text,
        "reply_to_message_id": reply_id,
    }
    connection = message.get("business_connection_id")
    if isinstance(connection, str):
        payload["business_connection_id"] = connection
    return NormalizedUpdate(
        update_id=update_id,
        kind=kind,
        chat_id=chat_id,
        message_id=message_id,
        user_id=user["id"] if user else None,
        text=text,
        is_command=is_command,
        command=command,
        command_args=args,
        chat_title=title,
        chat_type=chat_type,
        chat_username=username,
        chat_active=None,
        payload=payload,
    )


def _from_member(update_id: int, kind: str, body: Any) -> NormalizedUpdate:
    if not isinstance(body, dict):
        body = {}
    chat_id, title, chat_type, username = _chat_bits(body.get("chat"))
    actor = _user(body.get("from"))
    new_member = body.get("new_chat_member") if isinstance(body.get("new_chat_member"), dict) else {}
    old_member = body.get("old_chat_member") if isinstance(body.get("old_chat_member"), dict) else {}
    new_status = new_member.get("status") if isinstance(new_member.get("status"), str) else None
    old_status = old_member.get("status") if isinstance(old_member.get("status"), str) else None
    subject = _user(new_member.get("user"))
    active = None
    if kind == "my_chat_member" and new_status is not None:
        active = new_status in ("member", "administrator", "creator", "restricted")
    text = f"{old_status or '?'} → {new_status or '?'}"
    return NormalizedUpdate(
        update_id=update_id,
        kind=kind,
        chat_id=chat_id,
        message_id=None,
        user_id=actor["id"] if actor else None,
        text=text,
        is_command=False,
        command=None,
        command_args=None,
        chat_title=title,
        chat_type=chat_type,
        chat_username=username,
        chat_active=active,
        payload={
            "kind": kind,
            "chat": {"id": chat_id, "type": chat_type, "title": title, "username": username},
            "from": actor,
            "user": subject,
            "old_status": old_status,
            "new_status": new_status,
        },
    )


def _emojis(reactions: Any) -> list[str]:
    if not isinstance(reactions, list):
        return []
    out: list[str] = []
    for item in reactions:
        if not isinstance(item, dict):
            continue
        if item.get("type") == "emoji" and isinstance(item.get("emoji"), str):
            out.append(item["emoji"])
        elif isinstance(item.get("type"), str):
            out.append(item["type"])
    return out


def _from_reaction(update_id: int, body: Any) -> NormalizedUpdate:
    if not isinstance(body, dict):
        body = {}
    chat_id, title, chat_type, username = _chat_bits(body.get("chat"))
    actor = _user(body.get("user"))
    message_id = body.get("message_id") if isinstance(body.get("message_id"), int) else None
    emojis = _emojis(body.get("new_reaction"))
    text = " ".join(emojis) if emojis else "(removed)"
    return NormalizedUpdate(
        update_id=update_id,
        kind="message_reaction",
        chat_id=chat_id,
        message_id=message_id,
        user_id=actor["id"] if actor else None,
        text=text,
        is_command=False,
        command=None,
        command_args=None,
        chat_title=title,
        chat_type=chat_type,
        chat_username=username,
        chat_active=None,
        payload={
            "kind": "message_reaction",
            "chat": {"id": chat_id, "type": chat_type, "title": title, "username": username},
            "from": actor,
            "message_id": message_id,
            "new_reaction": emojis,
            "old_reaction": _emojis(body.get("old_reaction")),
        },
    )


def _count_label(reaction: Any) -> tuple[str | None, str | None]:
    if not isinstance(reaction, dict):
        return None, None
    kind = reaction.get("type") if isinstance(reaction.get("type"), str) else None
    if kind == "emoji" and isinstance(reaction.get("emoji"), str):
        return kind, reaction["emoji"]
    if kind == "custom_emoji" and isinstance(reaction.get("custom_emoji_id"), str):
        return kind, reaction["custom_emoji_id"]
    if kind:
        return kind, kind
    return None, None


def _from_reaction_count(update_id: int, body: Any) -> NormalizedUpdate:
    """message_reaction_count carries totals, not one user's old and new reaction."""
    if not isinstance(body, dict):
        body = {}
    chat_id, title, chat_type, username = _chat_bits(body.get("chat"))
    message_id = body.get("message_id") if isinstance(body.get("message_id"), int) else None
    counts: list[dict[str, Any]] = []
    raw = body.get("reactions")
    if isinstance(raw, list):
        for item in raw:
            if not isinstance(item, dict) or not isinstance(item.get("total_count"), int):
                continue
            kind, label = _count_label(item.get("type"))
            if label is None:
                continue
            counts.append({"type": kind, "emoji": label, "total_count": item["total_count"]})
    text = " ".join(f"{item['emoji']} {item['total_count']}" for item in counts) if counts else "(none)"
    return NormalizedUpdate(
        update_id=update_id,
        kind="message_reaction_count",
        chat_id=chat_id,
        message_id=message_id,
        user_id=None,
        text=text,
        is_command=False,
        command=None,
        command_args=None,
        chat_title=title,
        chat_type=chat_type,
        chat_username=username,
        chat_active=None,
        payload={
            "kind": "message_reaction_count",
            "chat": {"id": chat_id, "type": chat_type, "title": title, "username": username},
            "message_id": message_id,
            "reactions": counts,
        },
    )


def _from_business_connection(update_id: int, body: Any) -> NormalizedUpdate:
    if not isinstance(body, dict):
        body = {}
    user = _user(body.get("user"))
    user_chat = body.get("user_chat_id") if isinstance(body.get("user_chat_id"), int) else None
    enabled = body.get("is_enabled") if isinstance(body.get("is_enabled"), bool) else None
    text = "connected" if enabled else "disconnected"
    return NormalizedUpdate(
        update_id=update_id,
        kind="business_connection",
        chat_id=user_chat,
        message_id=None,
        user_id=user["id"] if user else None,
        text=text,
        is_command=False,
        command=None,
        command_args=None,
        chat_title=user["name"] if user else None,
        chat_type="private",
        chat_username=user.get("username") if user else None,
        chat_active=None,
        payload={
            "kind": "business_connection",
            "business_connection_id": body.get("id") if isinstance(body.get("id"), str) else None,
            "from": user,
            "user_chat_id": user_chat,
            "is_enabled": enabled,
            "can_reply": body.get("can_reply") if isinstance(body.get("can_reply"), bool) else None,
        },
    )


def _from_deleted(update_id: int, body: Any) -> NormalizedUpdate:
    if not isinstance(body, dict):
        body = {}
    chat_id, title, chat_type, username = _chat_bits(body.get("chat"))
    ids = body.get("message_ids")
    message_ids = [item for item in ids if isinstance(item, int)] if isinstance(ids, list) else []
    return NormalizedUpdate(
        update_id=update_id,
        kind="deleted_business_messages",
        chat_id=chat_id,
        message_id=message_ids[0] if message_ids else None,
        user_id=None,
        text=None,
        is_command=False,
        command=None,
        command_args=None,
        chat_title=title,
        chat_type=chat_type,
        chat_username=username,
        chat_active=None,
        payload={
            "kind": "deleted_business_messages",
            "chat": {"id": chat_id, "type": chat_type, "title": title, "username": username},
            "business_connection_id": body.get("business_connection_id")
            if isinstance(body.get("business_connection_id"), str) else None,
            "message_ids": message_ids,
        },
    )


def _other(update_id: int) -> NormalizedUpdate:
    return NormalizedUpdate(
        update_id=update_id,
        kind="other",
        chat_id=None,
        message_id=None,
        user_id=None,
        text=None,
        is_command=False,
        command=None,
        command_args=None,
        chat_title=None,
        chat_type=None,
        chat_username=None,
        chat_active=None,
        payload={"kind": "other"},
    )


_Handler = Callable[[int, Any], NormalizedUpdate]

_HANDLERS: dict[str, _Handler] = {
    "message": lambda update_id, body: _from_message(update_id, "message", body),
    "edited_message": lambda update_id, body: _from_message(update_id, "edited_message", body),
    "channel_post": lambda update_id, body: _from_message(update_id, "channel_post", body),
    "edited_channel_post": lambda update_id, body: _from_message(update_id, "edited_channel_post", body),
    "business_message": lambda update_id, body: _from_message(update_id, "business_message", body),
    "edited_business_message": lambda update_id, body: _from_message(update_id, "edited_business_message", body),
    "my_chat_member": lambda update_id, body: _from_member(update_id, "my_chat_member", body),
    "chat_member": lambda update_id, body: _from_member(update_id, "chat_member", body),
    "message_reaction": lambda update_id, body: _from_reaction(update_id, body),
    "message_reaction_count": lambda update_id, body: _from_reaction_count(update_id, body),
    "business_connection": lambda update_id, body: _from_business_connection(update_id, body),
    "deleted_business_messages": lambda update_id, body: _from_deleted(update_id, body),
}


def normalize(update: dict[str, Any]) -> NormalizedUpdate | None:
    update_id = update.get("update_id")
    if not isinstance(update_id, int):
        return None
    for key, handler in _HANDLERS.items():
        if key in update:
            return handler(update_id, update[key])
    return _other(update_id)
