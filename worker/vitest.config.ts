import { cloudflareTest } from "@cloudflare/vitest-plugin";
import { defineConfig } from "vitest/config";

export default defineConfig({
  plugins: [
    cloudflareTest({
      wrangler: { configPath: "./wrangler.jsonc" },
      miniflare: {
        bindings: {
          BOT_TOKEN: "123456789:AAtesttokentesttokentesttokentest12",
          TELEGRAM_WEBHOOK_SECRET: "test-webhook-secret-0123456789",
          XAI_API_KEY: "xai-test-key-000000",
          OWNER_ID: "111",
          AGENT_API_TOKEN: "agent-token-0123456789abcdef",
          WEBHOOK_URL: "https://routine.example/fire",
          WEBHOOK_BEARER: "routine-key-0123456789",
        },
      },
    }),
  ],
});
