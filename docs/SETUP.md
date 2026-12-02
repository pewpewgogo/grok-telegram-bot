# Setting up a Grok bot

There are **two ways** to get your own Grok bot. Both give you the same bot: it obeys only you, listens to everything that happens to it, and asks you before sending any message.

| | **Option 1: Managed bot** | **Option 2: Own bot** |
|---|---|---|
| Who creates the bot | [@grok_bot_father_agent](https://t.me/grok_bot_father_agent) creates it for you | You create it in [@BotFather](https://t.me/BotFather), or use one you already have |
| Token | Handled automatically, never shown | You copy it from @BotFather |
| Where it runs | On the @grok_bot_father_agent server | On the @grok_bot_father_agent server (2a) or **your own server** (2b) |
| Time | ~1 minute | ~3 minutes (2a) · ~10 minutes (2b) |
| New token | `/mybots` → 🔑 New token | `/revoke` in @BotFather, then paste the new token (2a) or update `.env` (2b) |

**No server at all?** Run your own bot (option 2) as a Cloudflare Worker instead: Telegram calls it by webhook and nothing has to stay on. See [worker/README.md](../worker/README.md).

Part B at the end is for the operator who runs @grok_bot_father_agent.

---

## Part A: Get your Grok bot

### Option 1: Managed bot, created by @grok_bot_father_agent

1. Open **[@grok_bot_father_agent](https://t.me/grok_bot_father_agent)** and press **Start**.
2. Tap **🤖 Create my Grok bot** (or send `/newbot`).
3. Telegram opens its "create bot" screen. Check the suggested name and username (it must end in `bot`) and confirm.
4. @grok_bot_father_agent replies **"✅ @your_bot is live and you are its owner."**
5. Open your new bot and press **Start**. It can only message you after you do this.

### Option 2: Own bot, created by you in @BotFather

First, create the bot:

1. Open **[@BotFather](https://t.me/BotFather)** and send `/newbot`. Skip this step if you already have a bot.
2. Choose a name, and a username ending in `bot`.
3. Copy the token BotFather sends you (it looks like `123456789:AAH…`). Keep it secret.

Then pick where it runs.

**2a. Hosted by @grok_bot_father_agent (no server needed)**

1. Open [@grok_bot_father_agent](https://t.me/grok_bot_father_agent) and tap **🔑 Use my own bot** (or send `/ownbot`).
2. Paste the token. The message is deleted immediately. The token is checked, you become the owner, and the bot starts.
3. Open your bot and press **Start**.

**2b. Self-hosted on your own server or computer**

You need Docker, or Python 3.11+, and an xAI API key from [console.x.ai](https://console.x.ai).

```bash
git clone https://github.com/pewpewgogo/grok-telegram-bot.git
cd grok-telegram-bot
cp .env.example .env
```

Edit `.env`:

```env
MODE=self
BOT_TOKEN=123456789:AAH...     # from @BotFather
OWNER_ID=111111111             # your Telegram user id (ask @userinfobot); optional
XAI_API_KEY=xai-...
```

Start it:

```bash
docker compose up -d --build   # or: pip install -r requirements.txt && python -m grokbot
```

Open your bot and press **Start**. If you left `OWNER_ID` empty, the logs print a one-time link (`https://t.me/<bot>?start=<code>`). Open it to become the owner.

---

## After setup (all options)

Your bot now:

- **obeys only you.** Commands from anyone else are ignored, and it tells you who tried.
- **listens to everything:** private messages, mentions and replies in groups, edits, channel posts, being added to or removed from chats, and more.
- **asks before every message it sends.** For each incoming message you get a card with Grok's draft and four buttons: **✅ Send · ✏️ Edit · 🔄 Regenerate · ❌ Discard**. Nothing is sent until you press Send.

### Useful next steps

| Goal | Do this |
|---|---|
| Use the bot in a group | Add it to the group. You'll get a "➕ Bot added" notice. If someone else added it, the notice has a "🚪 Leave this chat" button. |
| Let it see every group message, not just mentions | Make the bot a group admin, then send `/groupmode all` to your bot. |
| Change its personality | `/prompt You are a friendly support agent for my shop…` |
| Draft only when you ask | `/autodraft off`. Each message then gets "🤖 Draft with Grok" and "✏️ Write reply" buttons. |
| Post something yourself | `/say <chat_id> text` or `/draft <chat_id> what to write` (`/chats` lists chat ids). You still confirm first. |
| Use your own xAI key | `/setkey xai-…` (the message is deleted right away) |
| Let it answer your personal chats | Telegram → Settings → Telegram Business → Chatbots → pick your bot. Replies are sent **as you**, only after you confirm. |
| Stop, restart or remove it (options 1 and 2a) | Send `/mybots` to @grok_bot_father_agent |

Send `/help` to your bot for the full command list.

---

## Part B: Run @grok_bot_father_agent from this repository

The factory supports both options. For **Option 1** it uses Telegram's **managed bots** feature (Bot API 9.6, April 2026): users create bots through a keyboard button, and the factory receives a `managed_bot` update and fetches the token itself with `getManagedBotToken`. For **Option 2a**, users paste a BotFather token.

### 1. Prepare the factory bot

1. In [@BotFather](https://t.me/BotFather), open **@grok_bot_father_agent** and copy its token. Create the bot first if needed.
2. Turn on **Bot Management** for it: BotFather → your bot → **Bot Settings → Bot Management → Enable**. On startup the factory also tries to turn this on itself with `setMySettings(can_manage_bots=true)`, and logs a warning if it can't.
3. Get an xAI API key at [console.x.ai](https://console.x.ai).

### 2. Configure

```bash
git clone https://github.com/pewpewgogo/grok-telegram-bot.git
cd grok-telegram-bot
cp .env.example .env
```

Edit `.env`:

```env
MODE=managed
MANAGER_BOT_TOKEN=<token of @grok_bot_father_agent>
XAI_API_KEY=xai-...
GROK_MODEL=grok-4
# Optional: only these Telegram user ids may create bots (empty = anyone)
MANAGER_ALLOWED_USERS=
```

### 3. Run

```bash
docker compose up -d --build        # or: pip install -r requirements.txt && python -m grokbot
docker compose logs -f              # look for: "manager bot @grok_bot_father_agent is running"
```

All bots run in this one process. Their tokens, owners and drafts are stored in `data/grokbot.sqlite3`. Back up that file and keep it private, because it contains bot tokens. After a restart, every enabled bot starts again automatically.

### How ownership works

| Event | Result |
|---|---|
| Option 1: a user creates a bot with the button | That user becomes the owner, and the bot starts. |
| Option 2a: a user pastes a BotFather token | That user becomes the owner, unless another user already registered that bot. |
| The owner transfers the bot in Telegram | Telegram sends a new `managed_bot` update, and the new owner takes over automatically. |
| The owner taps **🔑 New token** in `/mybots` | The factory calls `replaceManagedBotToken` and restarts the bot. This only works for Option 1 bots. |

### Costs and limits

- Every draft is a Grok API call on **your** `XAI_API_KEY`, unless the owner sets their own key with `/setkey`. Use `MANAGER_ALLOWED_USERS` to limit who can create bots.
- Telegram limits how many bots one user can create; Premium users get a higher limit.
