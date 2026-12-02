---
name: summarize-new-messages
description: >-
  Summarize new messages a Telegram bot has received. Use when the person
  asks what the bot heard, for a digest of new updates, or to catch up
  without sending anything.
---

# Summarize new bot messages

Read only. Do not send or edit unless they ask after seeing the summary.

1. Call `get_me` if you do not yet know which bot this is.
2. Call `list_updates`. If you already summarized up to a cursor, pass that cursor so only newer updates come back. Page with `next_cursor` until the page is enough to summarize, or until there is no next cursor.
3. For a chat they care about, call `read_messages` with that chat id. Page with `next_cursor` only when the first page is not enough.
4. Skip empty media placeholders when the text is blank, and say that a message had media instead of inventing its contents.
5. Answer with one short section per chat: title or id, and the point of the new messages. Mention edits, reactions, member changes, channel posts, and business messages when they are in the page. Quote only what they need.
6. An update with `ignored_command` was not run. Mention it only if they asked about commands from other people.
7. Offer to draft a reply. Drafting follows the draft-and-send skill and still requires their yes before anything is sent.
