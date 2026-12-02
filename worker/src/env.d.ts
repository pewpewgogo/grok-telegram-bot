declare namespace Cloudflare {
  interface Env {
    BOT: DurableObjectNamespace<import("./bot-do").BotDO>;
    // secrets
    BOT_TOKEN: string;
    TELEGRAM_WEBHOOK_SECRET: string;
    XAI_API_KEY?: string;
    CLAIM_CODE?: string;
    AGENT_API_TOKEN?: string;
    WEBHOOK_BEARER?: string;
    WEBHOOK_HEADERS?: string;
    // vars
    OWNER_ID?: string;
    GROK_MODEL?: string;
    GROK_BASE_URL?: string;
    SYSTEM_PROMPT?: string;
    HISTORY_LIMIT?: string;
    WEBHOOK_URL?: string;
    WEBHOOK_FORMAT?: string;
    WEBHOOK_MAX_PER_HOUR?: string;
    AGENT_ALLOW_SEND?: string;
  }
  interface GlobalProps {
    mainModule: typeof import("./index");
    durableNamespaces: "BotDO";
  }
}
