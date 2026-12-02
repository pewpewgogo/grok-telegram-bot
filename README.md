# Telegram Bot

An MCP server and Cursor / Grok Bot plugin that reads what one Telegram bot receives and, once you turn sending on, sends or edits messages as that bot. It speaks the [Bot API](https://core.telegram.org/bots/api) with the token from [@BotFather](https://t.me/BotFather). It does not log in as a user account, and it does not use MTProto.

The same repository also contains the standalone Grok auto-reply app in `grokbot/`. The plugin does not draft replies by itself. It stores what the bot receives and lets the agent read and, with your yes, send.

Source: https://github.com/pewpewgogo/grok-telegram-bot. Author: [Volodya Plotvinov / DevLaunch](https://devlaunch.uk). License: MIT.

A bot token can read every update the bot is allowed to see and can send as that bot. Store it like a password. Revoke it in BotFather with `/revoke` if it leaks.

## Tools

| Tool | What it does |
| --- | --- |
| `get_me` | The bot's id, username, and owner. Includes a one-time `claim_url` when no owner is set. |
| `list_chats` | Chats the bot has seen, newest first. Page with `next_cursor`. |
| `list_updates` | Stored updates since a cursor, oldest first. This is the new-message feed. |
| `read_messages` | Stored messages in one chat, newest first. Page with `next_cursor`. |
| `get_chat_info` | Title, type, and username. |
| `send_message` | One text, with optional `reply_to` and `parse_mode`. Off until you turn sending on. |
| `edit_message` | Edit one message the bot sent. Off until you turn sending on. |

The last two tools change Telegram. They are not offered to the agent until you turn sending on, and they stay inside the limits you set. See [Sending](#sending). There is no bulk-send tool.

The Bot API cannot read a chat's history. The server long-polls `getUpdates` (it never sets a webhook) and stores what arrives: direct messages, group messages the bot can see (mentions, replies, and anything privacy mode lets through), edits, channel posts, member changes, reactions, and business messages. `list_updates` and `read_messages` read that store.

Chat arguments are a numeric id or an `@username` from `list_chats`.

## Sending

Sending is off by default. With no extra configuration the server registers only the five read tools.

To turn it on, set `TELEGRAM_ENABLE_WRITES` to `1` and set an allowlist:

| Variable | Default | Meaning |
| --- | --- | --- |
| `TELEGRAM_ENABLE_WRITES` | `0` | `1` registers `send_message` and `edit_message`. |
| `TELEGRAM_SEND_ALLOWLIST` | empty | The only chats that may receive a message: `@usernames` and numeric ids, separated by commas. `*` allows any chat. Empty means nothing can be sent. |
| `TELEGRAM_MAX_SENDS_PER_HOUR` | `20` | Sends and edits allowed in any one hour. |
| `TELEGRAM_REQUIRE_HUMAN_CONFIRM` | `1` | Refuses to send when the host app cannot show you the server's own confirmation prompt. `0` turns this off and leaves the agent's draft step as the only check. |

The server enforces these limits itself. A message the bot receives can try to talk the agent into sending something. It cannot talk the server out of its allowlist. The narrower the allowlist, the less a mistake can do. `*` leaves the agent as the only judge of who gets a message.

A send takes two calls:

1. The agent calls `send_message` with the chat and the text. Nothing is sent. The server resolves the chat, checks it against the allowlist, and returns a draft with a `draft_id`.
2. After you say yes, the agent calls again with the same chat, text, reply, and parse mode plus the `draft_id`. The server sends to the chat the draft resolved to.

A draft works once and expires after ten minutes. If the second call changes the chat or the text, the draft is discarded. `edit_message` works the same way, and its draft also includes the message id.

If the host app supports MCP elicitation, the server also shows you its own prompt before the second call sends. The prompt names the recipient and shows the text. The answer goes from the app to the server, not through the agent. If the app cannot show a prompt, nothing is sent. The draft step alone cannot prove you said yes, because the agent makes both calls. Set `TELEGRAM_REQUIRE_HUMAN_CONFIRM=0` only if you accept that.

Every write is logged to stderr as one line with the tool, the chat id, and the message id. The text is not logged. The bot token is removed from error text.

## Owner

The bot has one owner.

- Set `TELEGRAM_OWNER_ID` to your numeric Telegram user id (from [@userinfobot](https://t.me/userinfobot)), or leave it empty.
- When it is empty, `get_me` returns a one-time `https://t.me/<bot>?start=<code>` link. The first person to open it becomes the owner. The code works once.
- Updates from everyone else are stored and readable. Commands from them are marked `ignored_command` and are not run. The bot does not answer them.

## Skills

Generic instructions for the agent, with no personal chats or account details:

- `telegram-bot` — when to call which tool, and how to handle auth, the allowlist, and the hourly limit.
- `summarize-new-messages` — digest new stored updates without sending.
- `draft-and-send` — show a draft, then send only after an explicit yes.

A short always-on rule in `rules/telegram-bot-safety.mdc` repeats the confirmation requirement and the owner lock.

## Setup

You need Python 3.11 or newer and a bot token from @BotFather (`/newbot`).

In Cursor, install this repository as a plugin and set the variables under Plugins, Configure. The required one is `TELEGRAM_BOT_TOKEN`. The values are not in the repo.

`mcp.json` starts `python3 ${CURSOR_PLUGIN_ROOT}/bin/start.py`. On first launch that script installs `requirements-plugin.txt` into `.plugin-deps/` with pip. It keeps that output off stdout, and it does not pass `TELEGRAM_*` variables, or any value that contains the bot token, to pip. Later launches reuse the install until the requirements file changes. Set `TELEGRAM_MCP_SKIP_INSTALL=1` to fail instead of installing.

**Use a bot token that nothing else is polling.** Telegram delivers each update to only one `getUpdates` caller, and returns 409 Conflict when two run at once or a webhook is set. Do not give the plugin the same token as a running `grokbot` (self or managed). The two would take each other's updates, and the owner's Send button presses could be lost. Create a separate bot for the plugin.

The SQLite file (`data/telegram-bot.sqlite3`, or `TELEGRAM_DB_PATH`) holds the bot token, the claim code, and message text. Keep that file private. It is gitignored.

### Run over stdio

```bash
pip install -r requirements-plugin.txt
export TELEGRAM_BOT_TOKEN="123456789:AA..."
python -m telegram_bot_mcp
```

Or, from a checkout that has not installed anything yet:

```bash
export TELEGRAM_BOT_TOKEN="123456789:AA..."
python3 bin/start.py
```

Stdout is the MCP stream. Logs go to stderr.

Try it by asking who the bot is (`get_me`), then for new messages. With sending turned on, a send should stop on a draft until you confirm the text.

### Plugin files

```text
.cursor-plugin/plugin.json    manifest, including secret variable names
mcp.json                      stdio server command using ${CURSOR_PLUGIN_ROOT}
skills/*/SKILL.md             agent skills
rules/*.mdc                   safety rule
assets/logo.svg
.grok-plugin/plugin.json      Grok Build catalog manifest
.mcp.json                     stdio command relative to the plugin root
```

There is no root `plugin.json`. Cursor would treat that as an Agent Plugin manifest and might ignore `.cursor-plugin/plugin.json`.

### Submit it

1. The public repository is https://github.com/pewpewgogo/grok-telegram-bot. Do not commit `.env`, `.plugin-deps/`, or the SQLite file.
2. For the Cursor Marketplace, and therefore Grok Bot Connect apps, submit the repository at [cursor.com/marketplace/publish](https://cursor.com/marketplace/publish). The checklist there asks for a valid manifest, a description, a logo in the repo, a README, and every `${VAR}` in `mcp.json` declared under `variables`.
3. For the Grok Build catalog, point the marketplace entry at this plugin. That catalog reads `.grok-plugin/plugin.json` and `.mcp.json`.

## Safety

- The token stays in plugin settings and in the local database. It is not written to logs, and error strings that would have contained it are redacted.
- Message text is stored so you can read it later. It is not written to logs.
- Sending is off until you set `TELEGRAM_ENABLE_WRITES=1`.
- A send needs your yes in the app's own confirmation prompt. Apps that cannot show one cannot send, unless you set `TELEGRAM_REQUIRE_HUMAN_CONFIRM=0`.
- An empty allowlist sends nothing. `*` is the wide setting.
- Drafts expire after ten minutes and are thrown away if the chat or the text changes.
- Non-owners cannot change who owns the bot and cannot make it send.
- The server will not message many chats in one call.

## Telegram notes

- **Groups:** by default a bot only receives commands, mentions, and replies. To receive every message, turn off privacy mode in BotFather (`/setprivacy` → Disable) or make the bot an admin.
- **Member changes and reactions** arrive when the bot is an admin of the group.
- **Business messages** arrive after you connect the bot in Telegram → Settings → Telegram Business → Chatbots. The plugin stores them. It does not auto-reply.
- The bot can message a person only after they have opened it.

## Standalone Grok app

`grokbot/` is the original long-running bot. It is separate from the plugin. It drafts a Grok reply for incoming messages and sends the owner a confirmation card. Nothing is delivered until the owner presses Send.

| Mode | Who runs the server | Owner is |
| --- | --- | --- |
| `self` | The user runs their own bot | `OWNER_ID`, or whoever opens the one-time claim link printed in the logs |
| `managed` | You run a factory bot such as [@grok_bot_father_agent](https://t.me/grok_bot_father_agent); users create their bot with one button and it runs on your server | The Telegram user who registered the token |

Both modes can run in one process (set `MODE=managed` and also `BOT_TOKEN`).

To run one bot with no server at all, use the Cloudflare Worker version in [`worker/`](worker/README.md). It keeps the owner lock, confirm-before-send, the routine webhook and the agent tools, and runs on Telegram webhooks instead of polling.

### Setup

You need a bot token from [@BotFather](https://t.me/BotFather) (`/newbot`). In managed mode, the factory bot needs its own token as well. You also need an xAI API key from [console.x.ai](https://console.x.ai). Owners can use their own key with `/setkey`. Your Telegram user id, from [@userinfobot](https://t.me/userinfobot), is optional in self mode.

```bash
cp .env.example .env
pip install -r requirements.txt
python -m grokbot
```

Or with Docker:

```bash
cp .env.example .env
docker compose up -d --build
```

Data for this app is `data/grokbot.sqlite3` (the plugin uses a different file).

### Self mode

```env
MODE=self
BOT_TOKEN=123456789:AA...
OWNER_ID=111111111
XAI_API_KEY=xai-...
```

Open the bot and press Start. If `OWNER_ID` is empty, the logs print `https://t.me/<bot>?start=<code>`. That code works once.

### Managed mode

```env
MODE=managed
MANAGER_BOT_TOKEN=987654321:BB...   # e.g. @grok_bot_father_agent, with Bot Management enabled in @BotFather
MANAGER_ALLOWED_USERS=          # optional: comma-separated user ids allowed to create bots
XAI_API_KEY=xai-...
```

Users pick one of two options in the factory bot:

1. **Create my Grok bot (managed bot):** Telegram creates the bot (managed bots, Bot API 9.6), and the factory fetches its token itself. No BotFather and no token handling.
2. **Use my own bot:** the user creates a bot in @BotFather and pastes its token. They can also self-host it with `MODE=self` instead.

Either way the user becomes the owner and the bot starts. A token already registered by someone else is refused. `/mybots` lets users stop, start, or remove a bot, and rotate the token of a managed bot.

**Step-by-step guide for users and the operator: [docs/SETUP.md](docs/SETUP.md).**

### Owner commands

These work in a private chat with the standalone bot. The plugin does not implement them. Use the MCP tools instead.

| Command | What it does |
| --- | --- |
| `/status` | Settings and number of pending drafts |
| `/pending` | Shows drafts waiting for confirmation again |
| `/chats` | Chats the bot knows, with ids |
| `/say <chat_id> <text>` | Prepares a message; you confirm before it is sent |
| `/draft <chat_id> <instruction>` | Grok writes a message for that chat; you confirm |
| `/prompt <text>` / `/prompt reset` | Grok's system prompt for this bot |
| `/autodraft on\|off` | Draft automatically, or show "Draft with Grok / Write reply" buttons |
| `/groupmode mentions\|all` | In groups, react to mentions and replies only, or to every message |
| `/setkey <key>` / `/setkey clear` | Use your own xAI key (the message is deleted) |
| `/clear` | Forget conversation history |
| `/cancel` | Stop editing a draft |

Any other text you send the bot privately is a chat with Grok that only you see.

### Connecting an agent (optional)

Two optional pieces let an external agent, such as a routine that wakes on a webhook, work with the bot. Both are off until you set them, and both cover only your own bot: the self-hosted one, or the bots of the users listed in `AGENT_OWNERS`. Bots other people registered through the factory are never exposed.

**1. Webhook for messages that need a reply** (`WEBHOOK_URL`). For each DM, group mention or reply, or Telegram Business message, the bot still sends you the usual card, and also POSTs:

```json
{"event": "reply_needed", "bot": {"id": 1000, "username": "my_grok_bot"},
 "chat": {"id": 222, "type": "private", "title": "Ann"},
 "sender": {"id": 222, "name": "Ann", "username": "ann"},
 "message_id": 57, "text": "are you free tomorrow?",
 "draft_id": 12, "draft_text": "Yes, after 3pm works.", "date": "2026-12-02T10:30:00+00:00"}
```

No tokens or keys are in it. Edits, reactions, member changes, channel posts, commands and your own messages are not posted. At most `WEBHOOK_MAX_PER_HOUR` events go out per hour (default 180, under a 200 runs/hour routine cap); past that they're skipped and logged, and you still get the card. `WEBHOOK_HEADERS` adds headers such as `Authorization`, and `WEBHOOK_FORMAT=text` wraps the payload as `{"text": "<payload as a JSON string>"}` for receivers that expect a text field.

**2. Tools** (`AGENT_API_PORT` + `AGENT_API_TOKEN`). The bot serves them as an MCP server at `POST /mcp` and as plain JSON at `POST /api/tools/<name>`, both behind `Authorization: Bearer <AGENT_API_TOKEN>`:

| Tool | What it does |
|---|---|
| `list_chats` | Chats the bot knows, with ids |
| `read_messages` | Last messages of a chat (up to 50) |
| `list_drafts` | Drafts waiting for confirmation (or sent/discarded/all) |
| `update_draft` | Replace a draft's text. Nothing is sent: your card shows the new text |
| `confirm_send` | Send a draft by id. **Only when `AGENT_ALLOW_SEND=true`** |

> ⚠️ `AGENT_ALLOW_SEND=true` lets the agent send a reply without you pressing ✅ Send in Telegram. That is an exception to the bot's confirm-before-send rule, so it's off by default. When the agent sends, the card is marked "Confirmed by your agent" and you get a message. A draft can never be sent twice, even if you and the agent confirm at the same moment.

The server listens on `127.0.0.1` by default. For a cloud agent, put it behind HTTPS (a reverse proxy such as Caddy, or a tunnel) and set `AGENT_API_HOST=0.0.0.0` only if that proxy runs elsewhere.

### Standalone Telegram notes

- **Groups:** by default Telegram shows bots only commands, mentions, and replies. To see every message, turn off privacy mode in BotFather (`/setprivacy` → Disable) or make the bot an admin, then use `/groupmode all`.
- **Member changes and reactions** arrive only when the bot is an admin of the group.
- **Telegram Business:** connect the bot in Telegram → Settings → Telegram Business → Chatbots. The bot then drafts replies to your personal chats and sends them as you, again only after you press Send. Connections from anyone but the owner are ignored.
- The bot can message you only after you have pressed Start in it.

## Development

The standalone tests and the plugin tests can share one environment. `aiogram` 3.34 and `mcp` both accept the current `pydantic`. CI still runs them as two jobs.

```bash
pip install -r requirements-dev.txt
pytest tests/test_bot.py tests/test_grok.py tests/test_agent.py
```

```bash
pip install -r requirements-plugin.txt pytest pytest-asyncio
pytest tests/test_plugin.py tests/test_stdio.py
```

`tests/test_bot.py` runs real aiogram dispatching for the standalone app against a fake Telegram API and a fake Grok. It covers the owner lock, the confirm-before-send flow, group mentions, business chats, the ownership claim, managed registration, the webhook, and the agent tools. `tests/test_plugin.py` runs the plugin's owner lock, drafts, allowlist, rate limit, redaction, and stored updates against a fake Bot API. `tests/test_stdio.py` launches `bin/start.py` from this checkout, installs dependencies on first run, and checks `tools/list` over stdio. None of the tests log in to Telegram or print a real token.

Optional, for tests and local debugging only:

| Variable | Default | Meaning |
| --- | --- | --- |
| `TELEGRAM_API_BASE` | `https://api.telegram.org` | Bot API origin. |
| `TELEGRAM_DB_PATH` | `data/telegram-bot.sqlite3` | Plugin database. |
| `TELEGRAM_POLL_TIMEOUT` | `25` | `getUpdates` long-poll seconds. |
