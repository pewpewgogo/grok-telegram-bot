import { afterEach, describe, expect, it } from "vitest";
import { vi } from "vitest";
import {
  AGENT, deliver, dm, mockNet, OWNER, press, SECRET, sendUpdate, TOKEN, user, withStore, worker,
} from "./helpers";

afterEach(() => vi.unstubAllGlobals());

const mcp = (body: unknown, token = AGENT) => worker("/mcp", {
  method: "POST", headers: { Authorization: `Bearer ${token}`, "Content-Type": "application/json" },
  body: JSON.stringify(body),
});

const noTokenLeak = (net: ReturnType<typeof mockNet>) => {
  for (const c of net.calls) {
    if (c.url.startsWith("https://api.telegram.org/")) continue; // the token is part of the Bot API URL
    expect(JSON.stringify(c.body)).not.toContain(TOKEN);
  }
};

describe("Telegram webhook", () => {
  it("rejects requests without the secret header", async () => {
    mockNet();
    expect((await sendUpdate(dm(500, "hi"), "")).status).toBe(401);
    expect((await sendUpdate(dm(500, "hi"), "wrong-secret-wrong-secret")).status).toBe(401);
    expect((await sendUpdate(dm(500, "hi"))).status).toBe(200);
  });

  it("answers 401 on setup without the secret", async () => {
    mockNet();
    expect((await worker("/setup", { method: "POST" })).status).toBe(401);
  });

  it("sets the webhook with the secret and owner commands", async () => {
    const net = mockNet();
    const res = await worker("/setup", { method: "POST", headers: { Authorization: `Bearer ${SECRET}` } });
    expect(res.status).toBe(200);
    const body = await res.json<any>();
    expect(body.bot).toBe("@testgrok_bot");
    const sw = net.tg("setWebhook")[0].body;
    expect(sw.url).toBe("https://grokbot.example/telegram");
    expect(sw.secret_token).toBe(SECRET);
    expect(sw.allowed_updates).toContain("business_message");
    expect(net.tg("setMyCommands")[0].body.scope).toEqual({ type: "chat", chat_id: OWNER });
  });
});

describe("confirm before send", () => {
  it("drafts a reply for a stranger's DM, shows it only to the owner and posts the routine webhook", async () => {
    const net = mockNet({ grok: "Hi there!" });
    await deliver(dm(501, "hello bot"));
    const sends = net.tg("sendMessage");
    expect(sends.map((s) => s.body.chat_id)).toEqual([OWNER]);
    expect(sends[0].body.text).toContain("Hi there!");
    expect(sends[0].body.reply_markup.inline_keyboard[0][0].text).toBe("✅ Send");

    const [hook] = net.routine();
    expect(hook.headers.authorization).toBe("Bearer routine-key-0123456789");
    expect(hook.body).toMatchObject({ event: "reply_needed", chat: { id: 501, type: "private" },
      sender: { id: 501 }, text: "hello bot", draft_text: "Hi there!" });
    noTokenLeak(net);
  });

  it("sends only after the owner presses Send, exactly once", async () => {
    const net = mockNet({ grok: "Sure, see you at 5." });
    await deliver(dm(502, "can we meet?"));
    const draftId = net.routine()[0].body.draft_id;

    await deliver(press(502, `p:send:${draftId}`)); // stranger presses: ignored
    expect(net.tg("sendMessage").filter((s) => s.body.chat_id === 502)).toHaveLength(0);

    await deliver(press(OWNER, `p:send:${draftId}`));
    await deliver(press(OWNER, `p:send:${draftId}`)); // double tap
    const out = net.tg("sendMessage").filter((s) => s.body.chat_id === 502);
    expect(out).toHaveLength(1);
    expect(out[0].body.text).toBe("Sure, see you at 5.");
    expect(out[0].body.parse_mode).toBeUndefined();
    expect(await withStore((s) => s.getPending(draftId)!.status)).toBe("sent");
  });

  it("lets the owner edit a draft before sending", async () => {
    const net = mockNet();
    await deliver(dm(503, "question"));
    const draftId = net.routine()[0].body.draft_id;
    await deliver(press(OWNER, `p:edit:${draftId}`));
    await deliver(dm(OWNER, "My own words"));
    expect(await withStore((s) => s.getPending(draftId)!.text)).toBe("My own words");
    expect(net.tg("sendMessage").filter((s) => s.body.chat_id === 503)).toHaveLength(0);
    await deliver(press(OWNER, `p:send:${draftId}`));
    expect(net.tg("sendMessage").filter((s) => s.body.chat_id === 503)[0].body.text).toBe("My own words");
  });

  it("keeps the draft pending when sending fails", async () => {
    const net = mockNet({ failSendTo: 504 });
    await deliver(dm(504, "hey"));
    const draftId = net.routine()[0].body.draft_id;
    await deliver(press(OWNER, `p:send:${draftId}`));
    expect(await withStore((s) => s.getPending(draftId)!.status)).toBe("pending");
  });
});

describe("owner lock", () => {
  it("ignores commands from others and tells the owner", async () => {
    const net = mockNet();
    await deliver(dm(505, "/setkey xai-stolen"));
    await deliver(dm(505, "/autodraft off"));
    expect(net.tg("sendMessage").every((s) => s.body.chat_id === OWNER)).toBe(true);
    expect(net.tg("sendMessage")[0].body.text).toContain("Ignored command");
    expect(await withStore((s) => [s.get("xai_api_key"), s.get("auto_draft")])).toEqual([null, null]);
  });

  it("runs owner commands", async () => {
    const net = mockNet();
    await deliver(dm(OWNER, "/groupmode all"));
    expect(await withStore((s) => s.get("group_mode"))).toBe("all");
    await deliver(dm(OWNER, "/groupmode mentions"));
    await deliver(dm(OWNER, "/say -100200 Hello group"));
    const card = net.tg("sendMessage").at(-1)!;
    expect(card.body.chat_id).toBe(OWNER);
    expect(card.body.text).toContain("Hello group");
    expect(net.tg("sendMessage").filter((s) => s.body.chat_id === -100200)).toHaveLength(0);
  });

  it("ignores group messages that do not mention the bot, and drafts for mentions", async () => {
    const net = mockNet();
    const group = { id: -100300, type: "supergroup", title: "Team" };
    await deliver({ message: { message_id: 7, chat: group, from: user(506), text: "just chatting" } });
    expect(net.tg("sendMessage")).toHaveLength(0);
    await deliver({ message: { message_id: 8, chat: group, from: user(506), text: "@testgrok_bot help?",
      entities: [{ type: "mention", offset: 0, length: 13 }] } });
    expect(net.tg("sendMessage").map((s) => s.body.chat_id)).toEqual([OWNER]);
    expect(net.routine()[0].body.chat).toMatchObject({ id: -100300, type: "supergroup", title: "Team" });
  });

  it("ignores business messages from a connection that is not the owner's", async () => {
    const net = mockNet();
    await deliver({ business_connection: { id: "bc-other", user: user(507), is_enabled: true } });
    await deliver({ business_message: { message_id: 9, business_connection_id: "bc-other",
      chat: { id: 508, type: "private", first_name: "X" }, from: user(508), text: "hi" } });
    expect(net.tg("sendMessage")).toHaveLength(0);

    await deliver({ business_connection: { id: "bc-owner", user: user(OWNER), is_enabled: true } });
    await deliver({ business_message: { message_id: 10, business_connection_id: "bc-owner",
      chat: { id: 509, type: "private", first_name: "Y" }, from: user(509), text: "hello" } });
    expect(net.routine()[0].body.chat).toMatchObject({ id: 509, type: "business" });
  });
});

describe("agent tools", () => {
  it("needs the agent token", async () => {
    mockNet();
    expect((await mcp({ jsonrpc: "2.0", id: 1, method: "tools/list" }, "nope-nope-nope-nope")).status).toBe(401);
  });

  it("lists tools without confirm_send by default", async () => {
    mockNet();
    const res = await mcp({ jsonrpc: "2.0", id: 1, method: "tools/list" });
    const names = (await res.json<any>()).result.tools.map((t: any) => t.name);
    expect(names).toEqual(["list_chats", "read_messages", "list_drafts", "update_draft"]);
  });

  it("reads chats and updates a draft without sending", async () => {
    const net = mockNet();
    await deliver(dm(510, "what's up"));
    const draftId = net.routine()[0].body.draft_id;

    const call = async (name: string, args: unknown) =>
      (await mcp({ jsonrpc: "2.0", id: 2, method: "tools/call", params: { name, arguments: args } })).json<any>();

    const msgs = await call("read_messages", { chat_id: 510 });
    expect(msgs.result.structuredContent.messages.at(-1).text).toBe("what's up");

    const upd = await call("update_draft", { draft_id: draftId, text: "Agent text" });
    expect(upd.result.isError).toBe(false);
    expect(await withStore((s) => s.getPending(draftId)!.text)).toBe("Agent text");
    expect(net.tg("sendMessage").filter((s) => s.body.chat_id === 510)).toHaveLength(0);

    const send = await call("confirm_send", { draft_id: draftId });
    expect(send.result.isError).toBe(true);
    expect(send.result.content[0].text).toContain("disabled");
    expect(net.tg("sendMessage").filter((s) => s.body.chat_id === 510)).toHaveLength(0);
  });

  it("serves plain JSON tools", async () => {
    mockNet();
    const res = await worker("/api/tools/list_drafts", {
      method: "POST", headers: { Authorization: `Bearer ${AGENT}` }, body: "{}" });
    expect(res.status).toBe(200);
    expect(Array.isArray((await res.json<any>()).drafts)).toBe(true);
    const bad = await worker("/api/tools/confirm_send", {
      method: "POST", headers: { Authorization: `Bearer ${AGENT}` }, body: '{"draft_id": 1}' });
    expect(bad.status).toBe(400);
  });
});
