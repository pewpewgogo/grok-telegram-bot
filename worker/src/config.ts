/** Settings read from the Worker's vars and secrets (see wrangler.jsonc and README). */

/** Bindings, vars and secrets; declared in env.d.ts. */
export type Env = Cloudflare.Env;

export const DEFAULT_SYSTEM_PROMPT =
  "You are a helpful assistant replying on behalf of the bot owner in Telegram chats. " +
  "Write short, natural replies in the language of the conversation. " +
  "Never claim to have done things you cannot do. Output only the reply text.";

export interface Settings {
  botToken: string;
  botId: number;
  webhookSecret: string;
  ownerId: number | null;
  claimCode: string | null;
  xaiApiKey: string | null;
  grokModel: string;
  grokBaseUrl: string;
  systemPrompt: string;
  historyLimit: number;
  webhookUrl: string | null;
  webhookHeaders: Record<string, string>;
  webhookFormat: "json" | "text";
  webhookMaxPerHour: number;
  agentApiToken: string | null;
  agentAllowSend: boolean;
}

export class ConfigError extends Error {}

const TOKEN_RE = /^(\d{5,15}):[A-Za-z0-9_-]{30,}$/;
// Telegram allows 1-256 characters A-Z, a-z, 0-9, _ and - in secret_token.
const SECRET_RE = /^[A-Za-z0-9_-]{16,256}$/;

function str(v: string | undefined): string | null {
  const s = (v ?? "").trim();
  return s ? s : null;
}

function int(v: string | undefined, name: string, dflt: number | null): number | null {
  const s = str(v);
  if (s === null) return dflt;
  if (!/^-?\d+$/.test(s)) throw new ConfigError(`${name} must be a whole number`);
  return Number(s);
}

export function botIdFromToken(token: string): number {
  const m = TOKEN_RE.exec(token.trim());
  if (!m) throw new ConfigError("BOT_TOKEN does not look like a token from @BotFather");
  return Number(m[1]);
}

export function loadSettings(env: Env): Settings {
  const botToken = str(env.BOT_TOKEN);
  if (!botToken) throw new ConfigError("BOT_TOKEN secret is not set");
  const webhookSecret = str(env.TELEGRAM_WEBHOOK_SECRET);
  if (!webhookSecret || !SECRET_RE.test(webhookSecret)) {
    throw new ConfigError("TELEGRAM_WEBHOOK_SECRET must be 16-256 characters of A-Z, a-z, 0-9, _ or -");
  }
  const claimCode = str(env.CLAIM_CODE);
  if (claimCode && !/^[A-Za-z0-9_-]{16,64}$/.test(claimCode)) {
    throw new ConfigError("CLAIM_CODE must be 16-64 characters of A-Z, a-z, 0-9, _ or -");
  }
  const agentApiToken = str(env.AGENT_API_TOKEN);
  if (agentApiToken && agentApiToken.length < 16) {
    throw new ConfigError("AGENT_API_TOKEN must be at least 16 characters");
  }
  const webhookFormat = (str(env.WEBHOOK_FORMAT) ?? "json").toLowerCase();
  if (webhookFormat !== "json" && webhookFormat !== "text") {
    throw new ConfigError("WEBHOOK_FORMAT must be 'json' or 'text'");
  }
  const webhookUrl = str(env.WEBHOOK_URL);
  if (webhookUrl && !webhookUrl.startsWith("https://")) throw new ConfigError("WEBHOOK_URL must start with https://");

  const webhookHeaders: Record<string, string> = {};
  const rawHeaders = str(env.WEBHOOK_HEADERS);
  if (rawHeaders) {
    let parsed: unknown;
    try {
      parsed = JSON.parse(rawHeaders);
    } catch {
      throw new ConfigError('WEBHOOK_HEADERS must be a JSON object, e.g. {"X-Key": "..."}');
    }
    if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) {
      throw new ConfigError("WEBHOOK_HEADERS must be a JSON object");
    }
    for (const [k, v] of Object.entries(parsed)) webhookHeaders[k] = String(v);
  }
  const bearer = str(env.WEBHOOK_BEARER);
  if (bearer) webhookHeaders["Authorization"] = `Bearer ${bearer}`;

  return {
    botToken,
    botId: botIdFromToken(botToken),
    webhookSecret,
    ownerId: int(env.OWNER_ID, "OWNER_ID", null),
    claimCode,
    xaiApiKey: str(env.XAI_API_KEY),
    grokModel: str(env.GROK_MODEL) ?? "grok-4",
    grokBaseUrl: (str(env.GROK_BASE_URL) ?? "https://api.x.ai/v1").replace(/\/+$/, ""),
    systemPrompt: str(env.SYSTEM_PROMPT) ?? DEFAULT_SYSTEM_PROMPT,
    historyLimit: Math.max(1, Math.min(100, int(env.HISTORY_LIMIT, "HISTORY_LIMIT", 20)!)),
    webhookUrl,
    webhookHeaders,
    webhookFormat,
    webhookMaxPerHour: Math.max(0, int(env.WEBHOOK_MAX_PER_HOUR, "WEBHOOK_MAX_PER_HOUR", 180)!),
    agentApiToken,
    agentAllowSend: ["1", "true", "yes", "on"].includes((str(env.AGENT_ALLOW_SEND) ?? "").toLowerCase()),
  };
}

/** Constant-time string comparison (for secrets in headers). */
export function safeEqual(a: string, b: string): boolean {
  const enc = new TextEncoder();
  const x = enc.encode(a);
  const y = enc.encode(b);
  let diff = x.length ^ y.length;
  const n = Math.max(x.length, y.length);
  for (let i = 0; i < n; i++) diff |= (x[i % (x.length || 1)] ?? 0) ^ (y[i % (y.length || 1)] ?? 0);
  return diff === 0 && x.length === y.length;
}

/** Remove every occurrence of the given secrets from a string (for logs and error text). */
export function redact(text: string, ...secrets: (string | null | undefined)[]): string {
  let out = text;
  for (const s of secrets) if (s && s.length >= 8) out = out.split(s).join("[redacted]");
  return out;
}
