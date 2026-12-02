# Grok Telegram Bot

A Telegram bot powered by **xAI Grok** that:

- **Belongs to one owner.** It remembers its owner's Telegram user id and executes commands only from them. Commands from anyone else are never executed or answered; the owner just gets a "🚫 Ignored command from …" notice.
- **Listens to everything that happens to it:** direct messages, mentions and replies in groups (or every group message, if you want), edited messages, channel posts, being added to or removed from chats, member changes, reactions, and Telegram Business chats.
- **Never sends anything without confirmation.** For every incoming message it drafts a reply with Grok and sends the owner a card with **✅ Send / ✏️ Edit / 🔄 Regenerate / ❌ Discard** buttons. Nothing reaches anyone else until the owner presses Send.

## Two ways to run it

| Mode | Who runs the server | Owner is |
|---|---|---|
| `self` | The user runs their own bot | `OWNER_ID`, or whoever opens the one-time claim link printed in the logs |
| `managed` | You run a "factory" bot such as @grok_bot_father_agent; users create their bot with one button and it runs on your server | The Telegram user who registered the token |

Both modes can run in one process (set `MODE=managed` and also `BOT_TOKEN`).

## Setup

You need:

1. **A bot token** from [@BotFather](https://t.me/BotFather) (`/newbot`). In managed mode, one more token for the factory bot.
2. **An xAI API key** from [console.x.ai](https://console.x.ai). Owners can also use their own with `/setkey`.
3. **Your Telegram user id** (optional, self mode) from [@userinfobot](https://t.me/userinfobot).

```bash
cp .env.example .env      # fill in the values
pip install -r requirements.txt
python -m grokbot
```

Or with Docker:

```bash
cp .env.example .env
docker compose up -d --build
```

Data (owners, drafts, chat history) is stored in SQLite at `data/grokbot.sqlite3`.

### Self mode

```env
MODE=self
BOT_TOKEN=123456789:AA...
OWNER_ID=111111111
XAI_API_KEY=xai-...
```

Open your bot and press **Start**. If you left `OWNER_ID` empty, the logs print `https://t.me/<bot>?start=<code>`; open that link to become the owner. The code works only once.

### Managed mode

```env
MODE=managed
MANAGER_BOT_TOKEN=987654321:BB...   # e.g. @grok_bot_father_agent, with Bot Management enabled in @BotFather
MANAGER_ALLOWED_USERS=          # optional: comma-separated user ids allowed to create bots
XAI_API_KEY=xai-...
```

Users pick one of two options in the factory bot:

1. **🤖 Create my Grok bot (managed bot):** Telegram creates the bot (managed bots, Bot API 9.6), and the factory fetches its token itself. No BotFather and no token handling.
2. **🔑 Use my own bot:** the user creates a bot in @BotFather and pastes its token. They can also self-host it with `MODE=self` instead.

Either way the user becomes the owner and the bot starts. `/mybots` lets users stop, start or remove a bot, and rotate the token of a managed bot.

**Step-by-step guide for users and the operator: [docs/SETUP.md](docs/SETUP.md).**

## Owner commands (in a private chat with the bot)

| Command | What it does |
|---|---|
| `/status` | Settings and number of pending drafts |
| `/pending` | Shows drafts waiting for confirmation again |
| `/chats` | Chats the bot knows, with ids |
| `/say <chat_id> <text>` | Prepares a message; you confirm before it's sent |
| `/draft <chat_id> <instruction>` | Grok writes a message for that chat; you confirm |
| `/prompt <text>` / `/prompt reset` | Grok's system prompt for this bot |
| `/autodraft on\|off` | Draft automatically, or show "🤖 Draft with Grok / ✏️ Write reply" buttons |
| `/groupmode mentions\|all` | In groups, react to mentions and replies only, or to every message |
| `/setkey <key>` / `/setkey clear` | Use your own xAI key (the message is deleted) |
| `/clear` | Forget conversation history |
| `/cancel` | Stop editing a draft |

Any other text you send the bot privately is a chat with Grok that only you see.

## Connecting an agent (optional)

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

## Telegram notes

- **Groups:** by default Telegram shows bots only commands, mentions and replies. To see every message, turn off privacy mode in BotFather (`/setprivacy` → Disable) or make the bot an admin, then use `/groupmode all`.
- **Member changes and reactions** arrive only when the bot is an admin of the group.
- **Telegram Business:** connect the bot in Telegram → Settings → Telegram Business → Chatbots. The bot then drafts replies to your personal chats and sends them **as you**, again only after you press Send. Connections from anyone but the owner are ignored.
- The bot can message you only after you've pressed **Start** in it.

## Development

```bash
pip install -r requirements-dev.txt
pytest
```

The tests run real aiogram dispatching against a fake Telegram API and a fake Grok. They cover the owner lock, the confirm-before-send flow, group mentions, business chats, the ownership claim, managed registration, the webhook and the agent tools.
