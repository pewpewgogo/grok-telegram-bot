import { env, runDurableObjectAlarm, runInDurableObject } from "cloudflare:test";
import { exports } from "cloudflare:workers";
import { vi } from "vitest";
import type { BotDO } from "../src/bot-do";
import { Store } from "../src/store";

export const OWNER = 111;
export const BOT_ID = 123456789;
export const TOKEN = "123456789:AAtesttokentesttokentesttokentest12";
export const SECRET = "test-webhook-secret-0123456789";
export const AGENT = "agent-token-0123456789abcdef";

export interface Call {
  url: string;
  method?: string;
  headers: Record<string, string>;
  body: any;
}

/** Fake Telegram, Grok and routine endpoints; records every outbound request. */
export function mockNet(opts: { grok?: string; failSendTo?: number } = {}) {
  const calls: Call[] = [];
  let nextId = 1000;
  const fn = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input instanceof Request ? input.url : input);
    const headers = Object.fromEntries(new Headers(init?.headers).entries());
    const raw = init?.body ? String(init.body) : "";
    const body = raw ? JSON.parse(raw) : {};
    const ok = (result: unknown) => Response.json({ ok: true, result });
    if (url.startsWith("https://api.telegram.org/")) {
      const method = url.split("/").pop()!;
      calls.push({ url, method, headers, body });
      if (method === "getMe") return ok({ id: BOT_ID, is_bot: true, first_name: "Grok", username: "testgrok_bot" });
      if (method === "sendMessage") {
        if (opts.failSendTo !== undefined && body.chat_id === opts.failSendTo) {
          return Response.json({ ok: false, description: "Forbidden: bot was blocked by the user" }, { status: 403 });
        }
        return ok({ message_id: nextId++, chat: { id: body.chat_id, type: "private" }, text: body.text });
      }
      if (method === "getWebhookInfo") return ok({ url: "https://x/telegram", pending_update_count: 0 });
      return ok(true);
    }
    if (url.startsWith("https://api.x.ai/")) {
      calls.push({ url, headers, body });
      return Response.json({ choices: [{ message: { content: opts.grok ?? "Hello from Grok" } }] });
    }
    if (url.startsWith("https://routine.example/")) {
      calls.push({ url, headers, body });
      return Response.json({ ok: true });
    }
    throw new Error(`unexpected fetch ${url}`);
  });
  vi.stubGlobal("fetch", fn);
  const tg = (method: string) => calls.filter((c) => c.method === method);
  return { calls, tg, routine: () => calls.filter((c) => c.url.startsWith("https://routine.example/")) };
}

export function botStub() {
  return env.BOT.get(env.BOT.idFromName(`bot:${BOT_ID}`));
}

export function worker(path: string, init: RequestInit = {}) {
  return exports.default.fetch(new Request(`https://grokbot.example${path}`, init));
}

let updateId = 1;

export async function sendUpdate(update: Record<string, unknown>, secret = SECRET) {
  return worker("/telegram", {
    method: "POST",
    headers: { "Content-Type": "application/json", "X-Telegram-Bot-Api-Secret-Token": secret },
    body: JSON.stringify({ update_id: updateId++, ...update }),
  });
}

/** Run the queue until it is empty. */
export async function settle() {
  const stub = botStub();
  for (let i = 0; i < 100; i++) {
    await runDurableObjectAlarm(stub);
    const busy = await runInDurableObject(stub, (inst: BotDO, state) => {
      const queued = new Store(state.storage.sql).queued(1).length;
      return queued > 0 || (inst as unknown as { inflight: Map<number, unknown> }).inflight.size > 0;
    });
    if (!busy) return;
    await new Promise((r) => setTimeout(r, 10));
  }
  throw new Error("queue did not settle");
}

export async function deliver(update: Record<string, unknown>) {
  const res = await sendUpdate(update);
  if (res.status !== 200) throw new Error(`webhook answered ${res.status}`);
  await settle();
}

export function withStore<T>(fn: (s: Store) => T): Promise<T> {
  return runInDurableObject(botStub(), (_inst: BotDO, state) => fn(new Store(state.storage.sql)));
}

export const user = (id: number, first = "User", username?: string) =>
  ({ id, is_bot: false, first_name: first, ...(username ? { username } : {}) });

export const dm = (from: number, text: string, messageId = 1) => ({
  message: { message_id: messageId, date: 1700000000, chat: { id: from, type: "private", first_name: "User" },
    from: user(from), text },
});

export const press = (from: number, data: string, messageId = 5000) => ({
  callback_query: { id: `cq${from}${data}`, from: user(from), data,
    message: { message_id: messageId, chat: { id: from, type: "private" } } },
});
