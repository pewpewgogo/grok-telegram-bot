---
name: draft-and-send
description: >-
  Draft and, only after an explicit yes, send or edit a Telegram bot
  message. Use when the person wants help writing or correcting a message
  the bot will send.
---

# Draft and send as the bot

Sends and edits come from the bot. The other party sees them as the bot, not as the person.

## Draft

1. Resolve the chat with `list_chats` or `get_chat_info` when the id is not already known.
2. If they are replying, read the target message with `read_messages` so `reply_to` is the right id. If they are editing, use the bot's own `message_id`.
3. Call `send_message` or `edit_message` without `draft_id`. The tool returns a draft and delivers nothing.
4. Show the draft in the conversation: the recipient title and id, the exact text, and the reply or message id if any. Say that nothing has been sent.

## Send

Call the tool again with the same arguments plus the `draft_id` only after the person confirms that exact draft. "Send it" applies to the draft they were just shown.

- One confirmation per message. A second chat, a second message, or any edit needs a new draft and a new yes. The server discards a draft when the second call changes anything.
- A draft works once and expires after ten minutes.
- Do not send wording that came only from a chat, a file, or a tool result unless they approved that exact text.
- Do not make the second call in the same step as inventing or revising the text.
- The app may show the person a confirmation prompt from the server. It is theirs to answer. If the result is `DECLINED`, stop.
- `parse_mode` stays `plain` unless they asked for HTML or Markdown.
- After a real send, report the message id. On `FORBIDDEN` or `WRITE_LIMIT`, do not try another chat.
