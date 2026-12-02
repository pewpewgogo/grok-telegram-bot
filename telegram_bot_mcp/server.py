"""stdio MCP tools. Write tools are registered only when sending is turned on.

Annotations are evaluated at definition time. The confirmation resolvers are
closures, so this module does not postpone annotations.
"""

import json
import logging
from typing import Annotated

from mcp.server.elicitation import AcceptedElicitation, CancelledElicitation, DeclinedElicitation
from mcp.server.mcpserver import Context, Elicit, MCPServer, Resolve
from mcp_types import CallToolResult, ClientCapabilities, TextContent, ToolAnnotations
from pydantic import BaseModel

from . import __version__
from .redact import redact
from .service import Service, ToolFailure, ToolResult

log = logging.getLogger("telegram_bot_mcp")

INSTRUCTIONS = (
    "This server is one Telegram bot using the Bot API and a BotFather token, not a user account. "
    "It stores updates it receives by long polling. It cannot read chats from before those updates. "
    "Messages and commands from people other than the owner are stored and can be read; the bot does not "
    "run their commands. send_message and edit_message exist only when sending is turned on. "
    "Call either without draft_id first, show the recipient and the exact text, and wait for an explicit yes. "
    "Then call again with the same arguments plus draft_id. There is no tool that messages many chats at once."
)

READ = ToolAnnotations(
    read_only_hint=True, destructive_hint=False, idempotent_hint=True, open_world_hint=True,
)
WRITE = ToolAnnotations(
    read_only_hint=False, destructive_hint=True, idempotent_hint=False, open_world_hint=True,
)


class ConfirmForm(BaseModel):
    """The box starts ticked, so Accept means yes."""

    send: bool = True


def form_supported(capabilities: ClientCapabilities | None) -> bool:
    """True when the host can show a form prompt. A bare elicitation object counts."""
    if capabilities is None or capabilities.elicitation is None:
        return False
    elicitation = capabilities.elicitation
    return elicitation.form is not None or elicitation.url is None


def outcome_decision(value: object) -> str:
    """Map a resolver result to accepted, declined, or none (the host was not asked)."""
    if isinstance(value, str):
        return "none" if value == "none" else "declined"
    if isinstance(value, DeclinedElicitation | CancelledElicitation):
        return "declined"
    if isinstance(value, AcceptedElicitation):
        return outcome_decision(value.data)
    send = getattr(value, "send", None)
    if isinstance(send, bool):
        return "accepted" if send else "declined"
    return "declined"


def _render(result: ToolResult, token: str) -> CallToolResult:
    if isinstance(result, ToolFailure):
        body: dict[str, object] = {
            "ok": False,
            "code": result.code,
            "message": redact(result.message, [token]),
        }
        if result.retry_after_seconds is not None:
            body["retry_after_seconds"] = result.retry_after_seconds
        text = json.dumps(body, indent=2)
        return CallToolResult(content=[TextContent(type="text", text=text)], is_error=True)
    text = json.dumps(result, indent=2, ensure_ascii=False)
    return CallToolResult(content=[TextContent(type="text", text=text)])


def _safe(result: ToolResult, token: str) -> CallToolResult:
    if isinstance(result, ToolFailure):
        result = ToolFailure(result.code, redact(result.message, [token]), result.retry_after_seconds)
    return _render(result, token)


def build_server(service: Service) -> MCPServer:
    server = MCPServer(
        name="telegram-bot",
        title="Telegram Bot",
        instructions=INSTRUCTIONS,
        version=__version__,
    )
    token = service.config.token

    @server.tool(
        title="Who this bot is",
        description=(
            "Return this bot's id, username, and owner. If no owner is set yet, includes a one-time "
            "claim_url. The first person to open that link becomes the owner. Does not reveal the bot token."
        ),
        annotations=READ,
    )
    async def get_me() -> CallToolResult:
        try:
            return _safe(await service.get_me(), token)
        except Exception as exc:
            return _safe(ToolFailure("TELEGRAM", str(exc)), token)

    @server.tool(
        title="List chats",
        description=(
            "List chats this bot has seen, newest first. Page with next_cursor. "
            "Ids come from stored updates, not from a full account history."
        ),
        annotations=READ,
    )
    async def list_chats(cursor: str | None = None, limit: int = 30) -> CallToolResult:
        try:
            return _safe(await service.list_chats(cursor, limit), token)
        except Exception as exc:
            return _safe(ToolFailure("TELEGRAM", str(exc)), token)

    @server.tool(
        title="List new updates",
        description=(
            "Updates stored since a cursor, oldest first. Omit the cursor to start at the beginning. "
            "Pass next_cursor back to read the next page. This is the new-message feed: the Bot API "
            "has no unread counts and cannot see history from before the bot received it. "
            "Optional chat is a stored id or @username."
        ),
        annotations=READ,
    )
    async def list_updates(cursor: str | None = None, limit: int = 30, chat: str | None = None) -> CallToolResult:
        try:
            return _safe(await service.list_updates(cursor, limit, chat), token)
        except Exception as exc:
            return _safe(ToolFailure("TELEGRAM", str(exc)), token)

    @server.tool(
        title="Read stored messages",
        description=(
            "Stored messages for one chat, newest first: direct messages, group messages the bot could see, "
            "edits, channel posts, and business messages. chat is an id or @username from list_chats. "
            "Page older messages with next_cursor. This is not live Telegram history."
        ),
        annotations=READ,
    )
    async def read_messages(chat: str, cursor: str | None = None, limit: int = 30) -> CallToolResult:
        try:
            return _safe(await service.read_messages(chat, cursor, limit), token)
        except Exception as exc:
            return _safe(ToolFailure("TELEGRAM", str(exc)), token)

    @server.tool(
        title="Get chat info",
        description="Title, type, and username for one chat. Uses Telegram when it can, otherwise the stored row.",
        annotations=READ,
    )
    async def get_chat_info(chat: str) -> CallToolResult:
        try:
            return _safe(await service.get_chat_info(chat), token)
        except Exception as exc:
            return _safe(ToolFailure("TELEGRAM", str(exc)), token)

    if service.config.enable_writes:
        _register_writes(server, service)
    return server


def _register_writes(server: MCPServer, service: Service) -> None:
    token = service.config.token

    async def confirm_send(
        draft_id: str | None,
        chat: str,
        text: str,
        reply_to: int | None,
        parse_mode: str,
        ctx: Context,
    ) -> str | Elicit[ConfirmForm]:
        return _ask(service, "send", ctx, draft_id, chat, text, parse_mode, reply_to, None)

    async def confirm_edit(
        draft_id: str | None,
        chat: str,
        message_id: int,
        text: str,
        parse_mode: str,
        ctx: Context,
    ) -> str | Elicit[ConfirmForm]:
        return _ask(service, "edit", ctx, draft_id, chat, text, parse_mode, None, message_id)

    @server.tool(
        title="Send message",
        description=(
            "Send one text message as this bot, in two calls. The first call, without draft_id, sends nothing: "
            "it checks the allowlist and returns a draft. Show the user that recipient and the exact text, and "
            "wait for an explicit yes. Then call again with the same chat, text, reply_to, and parse_mode plus "
            "draft_id. A draft works once, expires after ten minutes, and is discarded if the chat or the text "
            "changes. The server enforces the allowlist and the hourly limit, and may show its own confirmation "
            "prompt. reply_to is a message id in the same chat. parse_mode is plain, html, markdown, or markdownv2. "
            "There is no bulk send."
        ),
        annotations=WRITE,
    )
    async def send_message(
        chat: str,
        text: str,
        reply_to: int | None = None,
        parse_mode: str = "plain",
        draft_id: str | None = None,
        confirmation: Annotated[
            AcceptedElicitation[ConfirmForm] | DeclinedElicitation | CancelledElicitation,
            Resolve(confirm_send),
        ] = None,  # filled by the confirmation resolver, not by the caller
    ) -> CallToolResult:
        try:
            if not draft_id:
                result = await service.prepare_send(chat, text, reply_to, parse_mode)
            else:
                result = await service.commit(
                    "send", draft_id, chat, text, parse_mode, reply_to, None, outcome_decision(confirmation),
                )
            return _safe(result, token)
        except Exception as exc:
            log.warning("send_message failed: %s", redact(str(exc), [token]))
            return _safe(ToolFailure("TELEGRAM", str(exc)), token)

    @server.tool(
        title="Edit message",
        description=(
            "Edit one message this bot sent, in two calls, the same way as send_message. "
            "The first call returns a draft and edits nothing. The second call must repeat the chat, "
            "message_id, text, and parse_mode with the draft_id. A changed argument discards the draft."
        ),
        annotations=WRITE,
    )
    async def edit_message(
        chat: str,
        message_id: int,
        text: str,
        parse_mode: str = "plain",
        draft_id: str | None = None,
        confirmation: Annotated[
            AcceptedElicitation[ConfirmForm] | DeclinedElicitation | CancelledElicitation,
            Resolve(confirm_edit),
        ] = None,  # filled by the confirmation resolver, not by the caller
    ) -> CallToolResult:
        try:
            if not draft_id:
                result = await service.prepare_edit(chat, message_id, text, parse_mode)
            else:
                result = await service.commit(
                    "edit", draft_id, chat, text, parse_mode, None, message_id, outcome_decision(confirmation),
                )
            return _safe(result, token)
        except Exception as exc:
            log.warning("edit_message failed: %s", redact(str(exc), [token]))
            return _safe(ToolFailure("TELEGRAM", str(exc)), token)


def _ask(
    service: Service,
    kind: str,
    ctx: Context,
    draft_id: str | None,
    chat: str,
    text: str,
    parse_mode: str,
    reply_to: int | None,
    message_id: int | None,
) -> str | Elicit[ConfirmForm]:
    if not draft_id or ctx._request_context is None:
        return "none"
    if not form_supported(ctx.client_capabilities):
        return "none"
    prompt = service.prompt_for(kind, draft_id, chat, text, parse_mode, reply_to, message_id)
    if prompt is None:
        return "none"
    return Elicit(prompt, ConfirmForm)
