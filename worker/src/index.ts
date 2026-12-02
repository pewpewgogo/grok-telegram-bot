/**
 * Grok Telegram bot on Cloudflare Workers.
 *
 *   POST /telegram         Telegram webhook (checks X-Telegram-Bot-Api-Secret-Token)
 *   POST /setup            setWebhook + owner commands   (Bearer TELEGRAM_WEBHOOK_SECRET)
 *   POST /teardown         deleteWebhook                 (Bearer TELEGRAM_WEBHOOK_SECRET)
 *   GET  /status           webhook and queue status      (Bearer TELEGRAM_WEBHOOK_SECRET)
 *   POST /mcp              MCP agent tools               (Bearer AGENT_API_TOKEN)
 *   GET  /api/tools        list tools                    (Bearer AGENT_API_TOKEN)
 *   POST /api/tools/<name> call one tool                 (Bearer AGENT_API_TOKEN)
 *   GET  /healthz
 */
import { ConfigError, type Env, loadSettings, safeEqual, type Settings } from "./config";

export { BotDO } from "./bot-do";

const json = (body: unknown, status = 200, headers: Record<string, string> = {}) =>
  new Response(body === null ? null : JSON.stringify(body), {
    status, headers: body === null ? headers : { "Content-Type": "application/json", ...headers },
  });

const raw = (text: string | null, status: number) =>
  new Response(text, { status, headers: text === null ? {} : { "Content-Type": "application/json" } });

function bearer(req: Request, want: string): boolean {
  return safeEqual(req.headers.get("Authorization") ?? "", `Bearer ${want}`);
}

function stub(env: Env, s: Settings) {
  return env.BOT.get(env.BOT.idFromName(`bot:${s.botId}`));
}

async function readJson(req: Request): Promise<{ ok: true; value: unknown } | { ok: false }> {
  try {
    const text = await req.text();
    return { ok: true, value: text ? JSON.parse(text) : {} };
  } catch {
    return { ok: false };
  }
}

export default {
  async fetch(req: Request, env: Env): Promise<Response> {
    const url = new URL(req.url);
    const path = url.pathname.replace(/\/+$/, "") || "/";
    if (path === "/healthz") return json({ ok: true });

    let s: Settings;
    try {
      s = loadSettings(env);
    } catch (e) {
      if (e instanceof ConfigError) {
        console.error(`config: ${e.message}`);
        return json({ error: "worker is not configured", detail: e.message }, 500);
      }
      throw e;
    }

    if (path === "/telegram") {
      if (req.method !== "POST") return json({ error: "method not allowed" }, 405, { Allow: "POST" });
      if (!safeEqual(req.headers.get("X-Telegram-Bot-Api-Secret-Token") ?? "", s.webhookSecret)) {
        return json({ error: "unauthorized" }, 401);
      }
      const body = await readJson(req);
      if (!body.ok) return json({ error: "body must be JSON" }, 400);
      await stub(env, s).enqueue(body.value as never);
      return json({ ok: true });
    }

    if (path === "/setup" || path === "/teardown" || path === "/status") {
      if (!bearer(req, s.webhookSecret)) return json({ error: "unauthorized" }, 401);
      const bot = stub(env, s);
      try {
        if (path === "/status") return json(await bot.status());
        if (req.method !== "POST") return json({ error: "method not allowed" }, 405, { Allow: "POST" });
        return json(path === "/setup" ? await bot.setup(`${url.origin}/telegram`) : await bot.teardown());
      } catch (e) {
        return json({ ok: false, error: (e as Error).message }, 502);
      }
    }

    if (path === "/mcp" || path === "/api/tools" || path.startsWith("/api/tools/")) {
      if (!s.agentApiToken) return json({ error: "agent tools are off (set AGENT_API_TOKEN)" }, 404);
      if (!bearer(req, s.agentApiToken)) return json({ error: "unauthorized" }, 401);
      const bot = stub(env, s);
      if (path === "/mcp") {
        if (req.method !== "POST") return new Response(null, { status: 405, headers: { Allow: "POST" } });
        const body = await readJson(req);
        if (!body.ok) return json({ jsonrpc: "2.0", id: null, error: { code: -32700, message: "parse error" } }, 400);
        const r = await bot.mcp(body.value);
        return raw(r.json, r.status);
      }
      if (path === "/api/tools") return raw(await bot.toolList(), 200);
      if (req.method !== "POST") return json({ error: "method not allowed" }, 405, { Allow: "POST" });
      const body = await readJson(req);
      if (!body.ok) return json({ error: "body must be JSON" }, 400);
      const r = await bot.tool(decodeURIComponent(path.slice("/api/tools/".length)), body.value);
      return raw(r.json, r.status);
    }

    return json({ error: "not found" }, 404);
  },
} satisfies ExportedHandler<Env>;
