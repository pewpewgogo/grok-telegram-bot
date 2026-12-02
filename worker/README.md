# Grok bot on Cloudflare Workers

The same owner-only Grok bot as `grokbot/`, running serverless on Cloudflare. Nothing has to stay on: Telegram calls the Worker by webhook, and the bot's data lives in a Durable Object's SQLite storage.

What stays the same as the polling app:

- The bot obeys only its owner (`OWNER_ID`, or whoever opens the one-time `CLAIM_CODE` link first). Commands from anyone else are ignored and reported to the owner.
- It listens to DMs, group mentions and replies, edits, channel posts, membership changes, reactions, and Telegram Business chats.
- Every Grok draft goes to the owner with ✅ Send, ✏️ Edit, 🔄 Regenerate and ❌ Discard. Nothing is sent to anyone else until the owner presses Send. A double tap sends once.
- The same owner commands: `/status`, `/pending`, `/chats`, `/say`, `/draft`, `/prompt`, `/autodraft`, `/groupmode`, `/setkey`, `/clear`, `/cancel`.
- The routine webhook (`WEBHOOK_URL`) gets the same `reply_needed` JSON, capped at `WEBHOOK_MAX_PER_HOUR`, and can carry `Authorization: Bearer <WEBHOOK_BEARER>`.
- The agent tools `list_chats`, `read_messages`, `list_drafts`, `update_draft`, and the opt-in `confirm_send` (`AGENT_ALLOW_SEND=true`, off by default), over MCP at `/mcp` and plain JSON at `/api/tools/<name>`.

What is different:

- One Worker runs one bot (self mode). Managed mode, the factory bot that hosts many users' bots, is not in this version.
- Telegram's webhook requests are checked against `TELEGRAM_WEBHOOK_SECRET` (the `X-Telegram-Bot-Api-Secret-Token` header). Anything else gets 401.
- Business messages are handled only when the Business connection belongs to the owner.
- A bot token can be used by the Worker or by the polling app, not both at once. Setting the webhook makes `getUpdates` fail. Use `/teardown` to switch back.

## Deploy

You need a Cloudflare account, Node.js 20 or newer, a bot token from @BotFather, an xAI API key, and your Telegram user id (from @userinfobot).

1. Stop the polling app if it runs with the same bot token.

2. Install and log in:

   ```bash
   cd worker
   npm ci
   npx wrangler login
   ```

3. Open `wrangler.jsonc` and fill in `vars`: `OWNER_ID` with your Telegram user id, and `WEBHOOK_URL` with the routine's webhook URL if you use one.

4. Deploy once to create the Worker. Note the `https://grokbot.<your-subdomain>.workers.dev` URL it prints.

   ```bash
   npx wrangler deploy
   ```

5. Set the secrets. Each command asks for the value.

   ```bash
   npx wrangler secret put BOT_TOKEN
   npx wrangler secret put XAI_API_KEY
   openssl rand -hex 32          # copy this as the webhook secret, and keep it for step 6
   npx wrangler secret put TELEGRAM_WEBHOOK_SECRET
   # optional:
   npx wrangler secret put WEBHOOK_BEARER    # the routine's key, sent as Authorization: Bearer ...
   npx wrangler secret put AGENT_API_TOKEN   # turns on /mcp and /api/tools (at least 16 characters)
   ```

6. Point Telegram at the Worker:

   ```bash
   curl -X POST https://grokbot.<your-subdomain>.workers.dev/setup \
     -H "Authorization: Bearer <the webhook secret>"
   ```

   It answers with the bot's username and the webhook URL. Open the bot in Telegram and press Start.

Check it any time with `GET /status` (same header). It shows Telegram's last webhook error, if any.

## Settings

Secrets (`npx wrangler secret put NAME`):

| Name | Required | Meaning |
| --- | --- | --- |
| `BOT_TOKEN` | yes | Token from @BotFather. |
| `TELEGRAM_WEBHOOK_SECRET` | yes | 16-256 characters of `A-Z a-z 0-9 _ -`. Telegram sends it with every update; it also protects `/setup`, `/teardown` and `/status`. |
| `XAI_API_KEY` | yes, unless the owner uses `/setkey` | xAI API key. |
| `CLAIM_CODE` | no | Use instead of `OWNER_ID`: the first person to open `https://t.me/<bot>?start=<CLAIM_CODE>` becomes the owner. `/setup` prints the link. |
| `WEBHOOK_BEARER` | no | Sent to `WEBHOOK_URL` as `Authorization: Bearer <value>`. |
| `WEBHOOK_HEADERS` | no | Other headers for `WEBHOOK_URL`, as a JSON object. |
| `AGENT_API_TOKEN` | no | Bearer token for `/mcp` and `/api/tools`. Unset means the agent tools are off. |

Vars (`wrangler.jsonc`): `OWNER_ID`, `GROK_MODEL` (default `grok-4`), `GROK_BASE_URL`, `SYSTEM_PROMPT`, `HISTORY_LIMIT` (20), `WEBHOOK_URL` (https only), `WEBHOOK_FORMAT` (`json` or `text`), `WEBHOOK_MAX_PER_HOUR` (180), `AGENT_ALLOW_SEND` (`false`).

No token or key is ever put in the webhook payload, tool results or logs. Telegram error text is cleaned of the bot token before it is logged or shown.

## Connecting an agent

With `AGENT_API_TOKEN` set, add an MCP server with URL `https://grokbot.<your-subdomain>.workers.dev/mcp` and header `Authorization: Bearer <AGENT_API_TOKEN>`. Or call `POST /api/tools/<name>` with a JSON body.

For the routine webhook, set `WEBHOOK_URL` to the routine's URL and `WEBHOOK_BEARER` to its key. Each message that needs a reply is posted as:

```json
{"event": "reply_needed", "bot": {"id": 1, "username": "my_grok_bot"},
 "chat": {"id": 42, "type": "private", "title": "Ann"}, "sender": {"id": 42, "name": "Ann", "username": "ann"},
 "message_id": 7, "text": "hi", "draft_id": 3, "draft_text": "Hello Ann!", "date": "2026-12-02T10:00:00.000Z"}
```

## Switching back to the polling app

```bash
curl -X POST https://grokbot.<your-subdomain>.workers.dev/teardown -H "Authorization: Bearer <the webhook secret>"
```

Then start `python -m grokbot` again. Drafts and history stay in the Worker's storage and are not copied over.

## How it works

`src/index.ts` checks the secret and hands each update to the bot's Durable Object (`src/bot-do.ts`), which stores it in a queue and answers Telegram right away. An alarm then works through the queue, up to 8 updates at a time, so a slow Grok reply does not make Telegram resend the update. An update that fails 3 times is dropped. The bot logic is in `src/bot.ts`, storage in `src/store.ts`, and the agent tools and routine webhook in `src/agent.ts`.

Cloudflare's free plan covers Workers and SQLite-backed Durable Objects for a single bot's traffic. Check your plan's limits if the bot is very busy.

## Development

```bash
npm test            # vitest inside the Workers runtime; Telegram, Grok and the routine are mocked
npm run typecheck
npx wrangler dev    # local run; put secrets in .dev.vars
```
