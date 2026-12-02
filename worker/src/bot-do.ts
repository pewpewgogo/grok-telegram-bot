/**
 * One Durable Object per bot. It owns the bot's SQLite storage and processes Telegram
 * updates from a queue: the Worker hands each update over and answers Telegram at once,
 * and an alarm works through the queue (Grok calls can take a while; Telegram would
 * otherwise time out and deliver the update again).
 */
import { DurableObject } from "cloudflare:workers";
import { AgentTools, handleMcp, postReplyNeeded, ToolError } from "./agent";
import { BOT_COMMANDS, BotLogic } from "./bot";
import { type Env, loadSettings, type Settings } from "./config";
import { Grok } from "./grok";
import { Store } from "./store";
import { ALLOWED_UPDATES, Telegram, type TgUpdate } from "./telegram";

const MAX_ATTEMPTS = 3;
const MAX_PARALLEL = 8;

export class BotDO extends DurableObject<Env> {
  private store: Store;
  private inflight = new Map<number, Promise<void>>();
  private alarmRunning = false;

  constructor(ctx: DurableObjectState, env: Env) {
    super(ctx, env);
    this.store = new Store(ctx.storage.sql);
  }

  private logic(): BotLogic {
    const settings: Settings = loadSettings(this.env);
    const tg = new Telegram(settings.botToken);
    const grok = new Grok(settings.xaiApiKey, settings.grokModel, settings.grokBaseUrl);
    const sink = settings.webhookUrl
      ? async (payload: Parameters<typeof postReplyNeeded>[2]) => {
        await postReplyNeeded(settings, this.store, payload);
      }
      : null;
    return new BotLogic(settings, this.store, tg, grok, sink);
  }

  /** Queue one update from Telegram. Returns quickly; the alarm does the work. */
  async enqueue(update: TgUpdate): Promise<void> {
    if (!update || typeof update.update_id !== "number") return;
    this.store.enqueue(update.update_id, JSON.stringify(update));
    if (this.alarmRunning) this.drain();
    else await this.ctx.storage.setAlarm(Date.now());
  }

  async alarm(): Promise<void> {
    this.alarmRunning = true;
    try {
      this.drain();
      while (this.inflight.size) {
        await Promise.race(this.inflight.values());
        this.drain();
      }
      if (Math.random() < 0.05) this.store.pruneDrafts();
    } finally {
      this.alarmRunning = false;
    }
    if (this.store.queued(1).length) await this.ctx.storage.setAlarm(Date.now());
  }

  /** Start processing queued updates that are not already running. */
  private drain(): void {
    for (const row of this.store.queued(50)) {
      if (this.inflight.size >= MAX_PARALLEL) return;
      if (this.inflight.has(row.update_id)) continue;
      const job = this.process(row).finally(() => this.inflight.delete(row.update_id));
      this.inflight.set(row.update_id, job);
    }
  }

  private async process(row: { update_id: number; body: string; attempts: number }): Promise<void> {
    if (row.attempts >= MAX_ATTEMPTS) {
      console.error(`dropping update ${row.update_id} after ${row.attempts} failed attempts`);
      this.store.dequeue(row.update_id);
      return;
    }
    this.store.bumpAttempt(row.update_id);
    try {
      await this.logic().handle(JSON.parse(row.body));
    } catch (e) {
      console.error(`update ${row.update_id} failed: ${(e as Error).message}`);
    }
    this.store.dequeue(row.update_id);
  }

  /** Point Telegram at this Worker and register the owner commands. */
  async setup(webhookUrl: string): Promise<Record<string, unknown>> {
    const logic = this.logic();
    const s = logic.settings;
    await logic.tg.call("setWebhook", {
      url: webhookUrl, secret_token: s.webhookSecret, allowed_updates: ALLOWED_UPDATES, max_connections: 40,
    });
    this.store.set("bot_username", null);
    const me = await logic.me();
    const owner = logic.ownerId();
    if (owner !== null) {
      await logic.tg.call("setMyCommands", { commands: BOT_COMMANDS, scope: { type: "chat", chat_id: owner } })
        .catch((e) => console.warn(`setMyCommands: ${(e as Error).message}`));
    }
    return {
      ok: true,
      bot: `@${me.username}`,
      webhook: webhookUrl,
      owner_id: owner,
      claim_link: owner === null && s.claimCode && me.username ? `https://t.me/${me.username}?start=${s.claimCode}` : null,
      note: owner === null && !s.claimCode ? "No owner: set OWNER_ID (or CLAIM_CODE) and run setup again." : undefined,
    };
  }

  /** Remove the webhook so the polling app (python -m grokbot) can use the token again. */
  async teardown(): Promise<Record<string, unknown>> {
    await this.logic().tg.call("deleteWebhook", { drop_pending_updates: false });
    return { ok: true, webhook: null };
  }

  async status(): Promise<Record<string, unknown>> {
    const logic = this.logic();
    const info = await logic.tg.call<Record<string, unknown>>("getWebhookInfo");
    return {
      ok: true, owner_set: logic.ownerId() !== null, queued: this.store.queued(50).length,
      pending_drafts: this.store.listPending().length,
      webhook: { url: info.url, pending_update_count: info.pending_update_count, last_error_message: info.last_error_message },
    };
  }

  // Agent calls return JSON text so the RPC boundary carries plain strings.
  async mcp(msg: unknown): Promise<{ status: number; json: string | null }> {
    const r = await handleMcp(new AgentTools(this.logic()), msg);
    return { status: r.status, json: r.body === null ? null : JSON.stringify(r.body) };
  }

  async toolList(): Promise<string> {
    return JSON.stringify({ tools: new AgentTools(this.logic()).specs() });
  }

  async tool(name: string, args: unknown): Promise<{ status: number; json: string }> {
    try {
      return { status: 200, json: JSON.stringify(await new AgentTools(this.logic()).call(name, args)) };
    } catch (e) {
      if (e instanceof ToolError) return { status: 400, json: JSON.stringify({ error: e.message }) };
      throw e;
    }
  }
}
