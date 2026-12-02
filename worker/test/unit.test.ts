import { env, runInDurableObject } from "cloudflare:test";
import { afterEach, describe, expect, it, vi } from "vitest";
import { AgentTools } from "../src/agent";
import { BotLogic } from "../src/bot";
import type { BotDO } from "../src/bot-do";
import { ConfigError, type Env, loadSettings, redact, safeEqual } from "../src/config";
import { Grok } from "../src/grok";
import { Store } from "../src/store";
import { Telegram } from "../src/telegram";
import { dm, mockNet, TOKEN } from "./helpers";

afterEach(() => vi.unstubAllGlobals());

const baseEnv = { BOT_TOKEN: TOKEN, TELEGRAM_WEBHOOK_SECRET: "s".repeat(20) } as unknown as Env;

describe("config", () => {
  it("validates secrets", () => {
    expect(() => loadSettings({ ...baseEnv, TELEGRAM_WEBHOOK_SECRET: "short" })).toThrow(ConfigError);
    expect(() => loadSettings({ ...baseEnv, BOT_TOKEN: "nope" })).toThrow(ConfigError);
    expect(() => loadSettings({ ...baseEnv, WEBHOOK_URL: "http://plain" })).toThrow(ConfigError);
    const s = loadSettings({ ...baseEnv, WEBHOOK_BEARER: "k".repeat(20), WEBHOOK_HEADERS: '{"X-A":"1"}' });
    expect(s.botId).toBe(123456789);
    expect(s.webhookHeaders).toEqual({ "X-A": "1", Authorization: `Bearer ${"k".repeat(20)}` });
    expect(s.agentAllowSend).toBe(false);
  });

  it("compares and redacts", () => {
    expect(safeEqual("abc", "abc")).toBe(true);
    expect(safeEqual("abc", "abd")).toBe(false);
    expect(safeEqual("abc", "abcd")).toBe(false);
    expect(safeEqual("", "")).toBe(true);
    expect(redact(`https://api.telegram.org/bot${TOKEN}/x failed`, TOKEN)).not.toContain(TOKEN);
  });
});

describe("claim link", () => {
  it("makes the first person with the code the owner, and nobody after", async () => {
    const net = mockNet();
    const stub = env.BOT.get(env.BOT.idFromName("claim-test"));
    await runInDurableObject(stub, async (_i: BotDO, state) => {
      const settings = { ...loadSettings({ ...baseEnv, CLAIM_CODE: "claim-code-0123456789" }) };
      const store = new Store(state.storage.sql);
      const bot = new BotLogic(settings, store, new Telegram(TOKEN), new Grok("k", "grok-4", "https://api.x.ai/v1"));
      await bot.onMessage(dm(900, "/start wrong-code-000000000").message as never);
      expect(bot.ownerId()).toBeNull();
      await bot.onMessage(dm(900, "/start claim-code-0123456789").message as never);
      expect(bot.ownerId()).toBe(900);
      await bot.onMessage(dm(901, "/start claim-code-0123456789").message as never);
      expect(bot.ownerId()).toBe(900);
    });
    expect(net.tg("sendMessage")[0].body.text).toContain("You are now the owner");
  });
});

describe("confirm_send when AGENT_ALLOW_SEND is on", () => {
  it("sends once and tells the owner", async () => {
    const net = mockNet();
    const stub = env.BOT.get(env.BOT.idFromName("allow-send-test"));
    await runInDurableObject(stub, async (_i: BotDO, state) => {
      const settings = loadSettings({ ...baseEnv, OWNER_ID: "111", AGENT_ALLOW_SEND: "true" });
      const store = new Store(state.storage.sql);
      const bot = new BotLogic(settings, store, new Telegram(TOKEN), new Grok("k", "grok-4", "https://api.x.ai/v1"));
      const tools = new AgentTools(bot);
      expect(tools.names()).toContain("confirm_send");
      const p = store.addPending({ chat_id: 777, text: "ok" });
      expect(await tools.call("confirm_send", { draft_id: p.id })).toMatchObject({ status: "sent" });
      await expect(tools.call("confirm_send", { draft_id: p.id })).rejects.toThrow("already sent");
    });
    expect(net.tg("sendMessage").filter((s) => s.body.chat_id === 777)).toHaveLength(1);
    expect(net.tg("sendMessage").some((s) => s.body.chat_id === 111 && s.body.text.includes("Your agent sent"))).toBe(true);
  });
});
