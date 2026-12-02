# Setting up a Grok bot with @grok_bot_father_agent

There are two parts:

- **Part A** is for people who want their own Grok bot. It takes about one minute and needs no server, code or token.
- **Part B** is for the operator who runs [@grok_bot_father_agent](https://t.me/grok_bot_father_agent) from this repository.

---

## Part A: Create your own Grok bot

1. Open **[@grok_bot_father_agent](https://t.me/grok_bot_father_agent)** in Telegram and press **Start**.
2. Tap **🤖 Create my Grok bot** at the bottom of the chat.
3. Telegram opens its own "create bot" screen. Check the suggested name and username (the username must end in `bot`) and confirm.
4. @grok_bot_father_agent replies **"✅ @your_bot is live and you are its owner."** You don't need to copy a token or visit @BotFather.
5. Open your new bot and press **Start**. It can only message you after you do this.

That's it. Your bot now:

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
| Stop it, restart it or get a new token | Send `/mybots` to @grok_bot_father_agent. |

Send `/help` to your bot for the full command list.

### Already have a bot from @BotFather?

Paste its token into @grok_bot_father_agent. The message is deleted immediately, and you become the bot's owner.

---

## Part B: Run @grok_bot_father_agent from this repository

The factory uses Telegram's **managed bots** feature (Bot API 9.6, April 2026). Users create bots through a keyboard button, and the factory receives a `managed_bot` update and fetches the token itself with `getManagedBotToken`.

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
| A user creates a bot with the button | That user becomes the owner, and the bot starts. |
| A user pastes a BotFather token | That user becomes the owner, unless another user already registered that bot. |
| The owner transfers the bot in Telegram | Telegram sends a new `managed_bot` update, and the new owner takes over automatically. |
| The owner taps **🔑 New token** in `/mybots` | The factory calls `replaceManagedBotToken` and restarts the bot. This only works for bots created through the button. |

### Costs and limits

- Every draft is a Grok API call on **your** `XAI_API_KEY`, unless the owner sets their own key with `/setkey`. Use `MANAGER_ALLOWED_USERS` to limit who can create bots.
- Telegram limits how many bots one user can create; Premium users get a higher limit.
