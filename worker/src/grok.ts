/** xAI Grok chat completions client (OpenAI-compatible API). */
import { redact } from "./config";

export class GrokError extends Error {}

export type ChatMessage = { role: "system" | "user" | "assistant"; content: string };

export class Grok {
  constructor(
    readonly apiKey: string | null,
    readonly model: string,
    readonly baseUrl: string,
    private fetcher: typeof fetch = (...a) => fetch(...a),
  ) {}

  async chat(messages: ChatMessage[], apiKey?: string | null, temperature = 0.7): Promise<string> {
    const key = apiKey || this.apiKey;
    if (!key) throw new GrokError("No xAI API key configured (set the XAI_API_KEY secret or use /setkey).");
    let res: Response;
    try {
      res = await this.fetcher(`${this.baseUrl}/chat/completions`, {
        method: "POST",
        headers: { Authorization: `Bearer ${key}`, "Content-Type": "application/json" },
        body: JSON.stringify({ model: this.model, messages, temperature }),
        signal: AbortSignal.timeout(120_000),
      });
    } catch (e) {
      throw new GrokError(redact(`Grok API request failed: ${String(e)}`, key));
    }
    let data: any = null;
    try {
      data = await res.json();
    } catch {
      /* ignore */
    }
    if (res.status !== 200) {
      const msg = data && typeof data === "object" ? JSON.stringify(data.error ?? data) : "";
      throw new GrokError(redact(`Grok API HTTP ${res.status}: ${msg}`.slice(0, 500), key));
    }
    const content = data?.choices?.[0]?.message?.content;
    if (typeof content !== "string") throw new GrokError("Unexpected Grok response");
    return content.trim();
  }
}
