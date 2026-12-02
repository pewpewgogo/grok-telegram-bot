/**
 * Agent integration, ported from grokbot/agent.py.
 *
 * - postReplyNeeded: POST a small JSON to WEBHOOK_URL for each message that needs a reply
 *   (DM, group mention or reply, owner's Business chat). No tokens or keys in the payload.
 *   Capped by WEBHOOK_MAX_PER_HOUR. Can send `Authorization: Bearer` via WEBHOOK_BEARER.
 * - AgentTools + handleMcp: list_chats, read_messages, list_drafts, update_draft and,
 *   only with AGENT_ALLOW_SEND=true, confirm_send. Served over MCP (POST /mcp) and plain
 *   JSON (POST /api/tools/<name>) behind AGENT_API_TOKEN.
 */
import { type BotLogic, MAX_DRAFT, type ReplyNeeded } from "./bot";
import type { Settings } from "./config";
import type { Store } from "./store";

export const MCP_PROTOCOL_VERSION = "2025-06-18";

export function webhookHost(url: string | null): string {
  try {
    return new URL(url ?? "").host;
  } catch {
    return "webhook";
  }
}

export async function postReplyNeeded(settings: Settings, store: Store, payload: ReplyNeeded,
  fetcher: typeof fetch = (...a) => fetch(...a)): Promise<boolean> {
  if (!settings.webhookUrl) return false;
  if (!store.allowWebhook(settings.webhookMaxPerHour)) {
    console.warn(`webhook: hourly cap of ${settings.webhookMaxPerHour} reached, not posting draft #${payload.draft_id} ` +
      "(owner still has the card)");
    return false;
  }
  const body = settings.webhookFormat === "json" ? payload : { text: JSON.stringify(payload) };
  try {
    const res = await fetcher(settings.webhookUrl, {
      method: "POST",
      headers: { "Content-Type": "application/json", ...settings.webhookHeaders },
      body: JSON.stringify(body),
      signal: AbortSignal.timeout(15_000),
    });
    if (res.status >= 300) {
      console.warn(`webhook: ${webhookHost(settings.webhookUrl)} answered ${res.status} for draft #${payload.draft_id}`);
      return false;
    }
    return true;
  } catch (e) {
    // Never log the URL or headers: they can carry keys.
    console.warn(`webhook: post for draft #${payload.draft_id} to ${webhookHost(settings.webhookUrl)} failed: ` +
      `${(e as Error).name}`);
    return false;
  }
}

export class ToolError extends Error {}

const BOT_ID = { type: "integer", description: "Bot id. Optional: this Worker runs one bot." };
export const TOOL_SPECS: Record<string, { description: string; inputSchema: Record<string, unknown> }> = {
  list_chats: {
    description: "List the chats the bot knows about, most recent first.",
    inputSchema: { type: "object", properties: { bot_id: BOT_ID } },
  },
  read_messages: {
    description: "Read the latest messages of one chat (oldest first). role 'assistant' = sent by the bot.",
    inputSchema: { type: "object", required: ["chat_id"], properties: {
      chat_id: { type: "integer" }, limit: { type: "integer", minimum: 1, maximum: 50, default: 20 }, bot_id: BOT_ID } },
  },
  list_drafts: {
    description: "List reply drafts. By default only those still waiting for confirmation.",
    inputSchema: { type: "object", properties: {
      status: { type: "string", enum: ["pending", "sent", "discarded", "all"], default: "pending" },
      limit: { type: "integer", minimum: 1, maximum: 100, default: 20 }, bot_id: BOT_ID } },
  },
  update_draft: {
    description: "Replace the text of a pending draft. Nothing is sent: the owner sees the new text " +
      "on the confirmation card in Telegram.",
    inputSchema: { type: "object", required: ["draft_id", "text"], properties: {
      draft_id: { type: "integer" }, text: { type: "string", minLength: 1, maxLength: MAX_DRAFT } } },
  },
  confirm_send: {
    description: "Send a pending draft now, exactly as it is, without waiting for the owner to press " +
      "Send in Telegram. The owner is told it was sent by the agent.",
    inputSchema: { type: "object", required: ["draft_id"], properties: { draft_id: { type: "integer" } } },
  },
};

function toInt(v: unknown, name: string): number {
  if (typeof v === "boolean" || v === null || v === undefined || v === "") throw new ToolError(`${name} must be an integer`);
  const n = Number(v);
  if (!Number.isInteger(n)) throw new ToolError(`${name} must be an integer`);
  return n;
}

const iso = (ts: number | null | undefined) => (ts ? new Date(ts * 1000).toISOString() : null);

export class AgentTools {
  constructor(private bot: BotLogic) {}

  names(): string[] {
    return Object.keys(TOOL_SPECS).filter((n) => n !== "confirm_send" || this.bot.settings.agentAllowSend);
  }

  specs() {
    return this.names().map((name) => ({ name, ...TOOL_SPECS[name] }));
  }

  private checkBot(a: Record<string, unknown>): number {
    if (this.bot.ownerId() === null) throw new ToolError("the bot has no owner yet");
    const id = this.bot.settings.botId;
    if (a.bot_id !== undefined && a.bot_id !== null && toInt(a.bot_id, "bot_id") !== id) {
      throw new ToolError(`unknown bot_id ${a.bot_id}`);
    }
    return id;
  }

  async call(name: string, args: unknown): Promise<Record<string, unknown>> {
    if (!this.names().includes(name)) {
      if (name === "confirm_send") {
        throw new ToolError("confirm_send is disabled. The owner must press Send in Telegram (or set AGENT_ALLOW_SEND=true).");
      }
      throw new ToolError(`unknown tool ${name}`);
    }
    const a = (args ?? {}) as Record<string, unknown>;
    if (typeof a !== "object" || Array.isArray(a)) throw new ToolError("arguments must be an object");
    const botId = this.checkBot(a);
    const store = this.bot.store;
    switch (name) {
      case "list_chats":
        return { bot_id: botId, chats: store.listChats().map((c) => ({
          chat_id: c.chat_id, title: c.title, type: c.type, active: !!c.active, last_seen: iso(c.last_seen) })) };
      case "read_messages": {
        const chatId = toInt(a.chat_id, "chat_id");
        if (!store.hasChat(chatId)) throw new ToolError(`unknown chat_id ${chatId}`);
        const limit = Math.max(1, Math.min(50, toInt(a.limit ?? 20, "limit")));
        return { bot_id: botId, chat_id: chatId, messages: store.getHistory(chatId, limit).map((h) => ({
          role: h.role, author: h.author, text: h.text, date: iso(h.ts) })) };
      }
      case "list_drafts": {
        const status = (a.status ?? "pending") as string;
        if (!["pending", "sent", "discarded", "all"].includes(status)) {
          throw new ToolError("status must be pending, sent, discarded or all");
        }
        const limit = Math.max(1, Math.min(100, toInt(a.limit ?? 20, "limit")));
        return { drafts: store.listDrafts(status === "all" ? null : status, limit).map((r) => ({
          draft_id: r.id, bot_id: botId, chat_id: r.chat_id, reply_to_message_id: r.reply_to_message_id,
          text: r.text || null, status: r.status, created: iso(r.created_at) })) };
      }
      case "update_draft": {
        const text = a.text;
        if (typeof text !== "string" || !text.trim()) throw new ToolError("text must be a non-empty string");
        if (text.length > MAX_DRAFT) throw new ToolError(`text is longer than ${MAX_DRAFT} characters`);
        const p = store.getPending(toInt(a.draft_id, "draft_id"));
        if (!p) throw new ToolError(`unknown draft_id ${a.draft_id}`);
        if (p.status !== "pending") throw new ToolError(`draft is already ${p.status}`);
        store.updatePending(p.id, { text });
        await this.bot.refreshCard(store.getPending(p.id)!,
          "✏️ Text updated by your agent. Nothing is sent until you press Send.");
        return { draft_id: p.id, status: "pending", text };
      }
      case "confirm_send": {
        const p = store.getPending(toInt(a.draft_id, "draft_id"));
        if (!p) throw new ToolError(`unknown draft_id ${a.draft_id}`);
        const err = await this.bot.sendPending(p, "agent");
        if (err) throw new ToolError(err);
        return { draft_id: p.id, status: "sent", chat_id: p.chat_id };
      }
    }
    throw new ToolError(`unknown tool ${name}`);
  }
}

type RpcResult = { status: number; body: unknown };

const rpcErr = (id: unknown, code: number, message: string) => ({ jsonrpc: "2.0", id, error: { code, message } });

/** Stateless MCP over streamable HTTP with JSON responses. */
export async function handleMcp(tools: AgentTools, msg: unknown): Promise<RpcResult> {
  if (!msg || typeof msg !== "object" || Array.isArray(msg)) return { status: 400, body: rpcErr(null, -32600, "invalid request") };
  const m = msg as { id?: unknown; method?: string; params?: Record<string, any> };
  if (!("id" in m)) return { status: 202, body: null }; // notification
  const params = m.params ?? {};
  const ok = (result: unknown) => ({ status: 200, body: { jsonrpc: "2.0", id: m.id, result } });
  switch (m.method) {
    case "initialize":
      return ok({
        protocolVersion: params.protocolVersion || MCP_PROTOCOL_VERSION,
        capabilities: { tools: { listChanged: false } },
        serverInfo: { name: "grokbot-worker", version: "1.0" },
        instructions: "Tools for the owner's Grok Telegram bot. Drafts wait for the owner's confirmation in " +
          "Telegram; confirm_send exists only if the owner enabled it.",
      });
    case "ping":
      return ok({});
    case "tools/list":
      return ok({ tools: tools.specs() });
    case "tools/call":
      try {
        const out = await tools.call(String(params.name ?? ""), params.arguments);
        return ok({ content: [{ type: "text", text: JSON.stringify(out) }], structuredContent: out, isError: false });
      } catch (e) {
        if (!(e instanceof ToolError)) throw e;
        return ok({ content: [{ type: "text", text: e.message }], isError: true });
      }
    default:
      return { status: 200, body: rpcErr(m.id, -32601, `method not found: ${m.method}`) };
  }
}
