/**
 * The Grok bot's behaviour, ported from grokbot/worker.py.
 *
 * - Obeys commands only from its owner (OWNER_ID, or whoever opens the CLAIM_CODE link first).
 * - Reports DMs, group mentions and replies, edits, channel posts, membership changes,
 *   reactions and Telegram Business chats to the owner.
 * - Drafts replies with Grok and sends nothing to anyone but the owner until the owner
 *   presses Send on the confirmation card.
 */
import { safeEqual, type Settings } from "./config";
import { type ChatMessage, type Grok, GrokError } from "./grok";
import type { Pending, Store } from "./store";
import type {
  InlineKeyboard, Telegram, TgBusinessConnection, TgCallbackQuery, TgChat, TgChatMemberUpdated, TgMessage,
  TgReactionUpdated, TgUpdate, TgUser,
} from "./telegram";

export const MAX_QUOTE = 1500;
export const MAX_DRAFT = 3500;

export const HELP = `<b>Owner commands</b> (only you can use them, only here in private):
/status – bot status and settings
/pending – list drafts waiting for your confirmation
/chats – chats the bot knows about (with ids)
/say <code>chat_id text</code> – prepare a message (you confirm before it is sent)
/draft <code>chat_id instruction</code> – Grok writes a message for that chat, you confirm
/prompt <code>text</code> – set Grok's system prompt (/prompt reset to restore default)
/autodraft on|off – draft a Grok reply automatically for every incoming message
/groupmode mentions|all – in groups react only to mentions/replies, or to every message
/setkey <code>xai-key</code> – use your own xAI API key (/setkey clear to remove)
/clear – forget Grok conversation history
/cancel – stop editing a draft

Any other text you send here is a private chat with Grok (only you see it).
Nothing is ever sent to other people until you press <b>✅ Send</b>.`;

export const BOT_COMMANDS = [
  ["status", "Bot status and settings"], ["pending", "Drafts waiting for confirmation"],
  ["chats", "Chats the bot knows"], ["say", "Prepare a message: /say chat_id text"],
  ["draft", "Grok writes a message: /draft chat_id instruction"], ["prompt", "Set Grok's system prompt"],
  ["autodraft", "on|off"], ["groupmode", "mentions|all"], ["setkey", "Use your own xAI key"],
  ["clear", "Forget Grok history"], ["cancel", "Stop editing a draft"], ["help", "Help"],
].map(([command, description]) => ({ command, description }));

const STATUS_LINE: Record<string, string> = {
  sending: "⏳ <b>Sending…</b>", sent: "✅ <b>Sent.</b>", discarded: "❌ <b>Discarded.</b>",
  failed: "⚠️ <b>Sending failed.</b>",
};

const ACTIVE = new Set(["member", "administrator", "creator", "restricted"]);

export function esc(s: string | null | undefined): string {
  return (s ?? "").replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;");
}

export function cut(s: string, n: number): string {
  const chars = Array.from(s);
  return chars.length <= n ? s : chars.slice(0, n - 1).join("") + "…";
}

export function fullName(u: { first_name?: string; last_name?: string; title?: string } | undefined | null): string {
  if (!u) return "";
  return [u.first_name, u.last_name].filter(Boolean).join(" ") || u.title || "";
}

function who(u: TgUser | undefined): string {
  if (!u) return "unknown";
  const at = u.username ? ` @${u.username}` : "";
  return `${esc(fullName(u))}${esc(at)} (<code>${u.id}</code>)`;
}

function chatLabel(chat: TgChat): string {
  return chat.type === "private" ? "private chat" : `“${esc(chat.title)}” (<code>${chat.id}</code>)`;
}

const CONTENT_TYPES = ["photo", "video", "animation", "document", "audio", "voice", "video_note", "sticker",
  "location", "venue", "contact", "poll", "dice", "story", "game", "invoice"];

export function contentType(m: TgMessage): string {
  if (m.text !== undefined) return "text";
  return CONTENT_TYPES.find((k) => m[k] !== undefined) ?? "message";
}

export function msgText(m: TgMessage): string {
  if (m.text) return m.text;
  if (m.caption) return `[${contentType(m)}] ${m.caption}`;
  return `[${contentType(m)}]`;
}

function chatTitle(chat: TgChat): string | null {
  return chat.title || fullName(chat) || null;
}

/** "/cmd@bot args" -> {cmd, target, args} */
function parseCommand(text: string): { cmd: string; target: string | null; args: string } | null {
  const m = /^\/([A-Za-z0-9_]+)(?:@([A-Za-z0-9_]+))?(?:\s+([\s\S]*))?$/.exec(text.trim());
  if (!m) return null;
  return { cmd: m[1].toLowerCase(), target: m[2]?.toLowerCase() ?? null, args: (m[3] ?? "").trim() };
}

function parseTarget(args: string): [number, string] | null {
  const m = /^(-?\d+)\s+([\s\S]+)$/.exec(args);
  return m ? [Number(m[1]), m[2].trim()] : null;
}

export interface ReplyNeeded {
  event: "reply_needed";
  bot: { id: number; username: string | null };
  chat: { id: number; type: string; title: string | null };
  sender: { id: number; name: string; username: string | null } | null;
  message_id: number;
  text: string;
  draft_id: number;
  draft_text: string | null;
  date: string | null;
}

export type ReplyNeededSink = (payload: ReplyNeeded) => Promise<void>;

export class BotLogic {
  constructor(
    readonly settings: Settings,
    readonly store: Store,
    readonly tg: Telegram,
    readonly grok: Grok,
    private onReplyNeeded: ReplyNeededSink | null = null,
  ) {}

  // ---- owner & identity ----------------------------------------------------------
  ownerId(): number | null {
    return this.settings.ownerId ?? this.store.getInt("owner_id");
  }

  isOwner(u: TgUser | undefined): boolean {
    const o = this.ownerId();
    return !!u && o !== null && u.id === o;
  }

  async me(): Promise<{ id: number; username: string | null }> {
    const username = this.store.get("bot_username");
    if (username !== null) return { id: this.settings.botId, username: username || null };
    const me = await this.tg.call<TgUser>("getMe");
    this.store.set("bot_username", me.username ?? "");
    return { id: me.id, username: me.username ?? null };
  }

  setting(key: "system_prompt" | "xai_api_key"): string | null {
    return this.store.get(key);
  }

  autoDraft(): boolean {
    return this.store.get("auto_draft") !== "0";
  }

  groupMode(): "mentions" | "all" {
    return this.store.get("group_mode") === "all" ? "all" : "mentions";
  }

  // ---- Grok -------------------------------------------------------------------------
  historyMessages(chatId: number): ChatMessage[] {
    return this.store.getHistory(chatId, this.settings.historyLimit).map((h) => ({
      role: h.role,
      content: h.role === "assistant" ? h.text : `${h.author || "user"}: ${h.text}`,
    }));
  }

  async generateDraft(p: Pending): Promise<string> {
    const system = this.setting("system_prompt") || this.settings.systemPrompt;
    const { username } = await this.me();
    const meName = username ? `@${username}` : "the bot";
    const messages: ChatMessage[] = [{ role: "system", content: `${system}\nYou are the Telegram bot ${meName}.` }];
    messages.push(...this.historyMessages(p.chat_id));
    const meta = JSON.parse(p.context || "{}");
    if (meta.kind === "instruction") {
      messages.push({ role: "user", content: `[Owner instruction] Write the message to send to this chat: ${meta.text ?? ""}` });
    } else if (messages[messages.length - 1].role !== "user") {
      messages.push({ role: "user", content: "[Owner instruction] Write a suitable reply to this chat." });
    }
    return cut(await this.grok.chat(messages, this.setting("xai_api_key")), MAX_DRAFT);
  }

  // ---- cards --------------------------------------------------------------------------
  static cardKeyboard(p: Pending): InlineKeyboard | undefined {
    if (p.status !== "pending") return undefined;
    const b = (text: string, data: string) => ({ text, callback_data: data });
    if (p.text) {
      return { inline_keyboard: [
        [b("✅ Send", `p:send:${p.id}`), b("✏️ Edit", `p:edit:${p.id}`)],
        [b("🔄 Regenerate", `p:regen:${p.id}`), b("❌ Discard", `p:drop:${p.id}`)],
      ] };
    }
    return { inline_keyboard: [
      [b("🤖 Draft with Grok", `p:regen:${p.id}`), b("✏️ Write reply", `p:edit:${p.id}`)],
      [b("❌ Ignore", `p:drop:${p.id}`)],
    ] };
  }

  static cardText(p: Pending, note?: string | null): string {
    let body = p.header || `📝 Draft #${p.id}`;
    body += p.text
      ? `\n\n🤖 <b>Reply to send</b> → chat <code>${p.chat_id}</code>:\n<blockquote>${esc(p.text)}</blockquote>`
      : "\n\n<i>No draft yet.</i>";
    if (STATUS_LINE[p.status]) body += `\n\n${STATUS_LINE[p.status]}`;
    if (note) body += `\n\n${note}`;
    return cut(body, 4000);
  }

  async notifyOwner(text: string, replyMarkup?: InlineKeyboard): Promise<TgMessage | null> {
    const owner = this.ownerId();
    if (owner === null) {
      console.warn("no owner yet; dropping notification");
      return null;
    }
    try {
      return await this.tg.sendMessage(owner, cut(text, 4000), {
        parse_mode: "HTML", link_preview_options: { is_disabled: true },
        ...(replyMarkup ? { reply_markup: replyMarkup } : {}),
      });
    } catch (e) {
      console.warn(`cannot notify owner: ${(e as Error).message}`);
      return null;
    }
  }

  async createAndShowPending(header: string, opts: { chat_id: number; reply_to?: number; business_connection_id?: string;
    context?: Record<string, unknown>; text?: string; auto_draft?: boolean }): Promise<Pending> {
    let p = this.store.addPending({
      chat_id: opts.chat_id, text: opts.text ?? "", reply_to_message_id: opts.reply_to ?? null,
      business_connection_id: opts.business_connection_id ?? null,
      context: JSON.stringify(opts.context ?? { kind: "reply" }), header,
    });
    let note: string | null = null;
    if (!opts.text && (opts.auto_draft ?? this.autoDraft())) {
      try {
        this.store.updatePending(p.id, { text: await this.generateDraft(p) });
        p = this.store.getPending(p.id)!;
      } catch (e) {
        if (!(e instanceof GrokError)) throw e;
        note = `⚠️ Grok error: ${esc(e.message)}`;
      }
    }
    const msg = await this.notifyOwner(BotLogic.cardText(p, note), BotLogic.cardKeyboard(p));
    if (msg) this.store.updatePending(p.id, { owner_card_message_id: msg.message_id });
    return this.store.getPending(p.id)!;
  }

  async refreshCard(p: Pending, note?: string | null): Promise<void> {
    const text = BotLogic.cardText(p, note);
    const kb = BotLogic.cardKeyboard(p);
    const owner = this.ownerId();
    if (p.owner_card_message_id && owner !== null) {
      try {
        await this.tg.call("editMessageText", {
          chat_id: owner, message_id: p.owner_card_message_id, text, parse_mode: "HTML",
          link_preview_options: { is_disabled: true }, reply_markup: kb ?? { inline_keyboard: [] },
        });
        return;
      } catch {
        /* card too old or deleted: send a new one */
      }
    }
    const msg = await this.notifyOwner(text, kb);
    if (msg) this.store.updatePending(p.id, { owner_card_message_id: msg.message_id });
  }

  /** Send an approved draft. Returns null on success, or the reason it was not sent. */
  async sendPending(p: Pending, by: "owner" | "agent" = "owner"): Promise<string | null> {
    if (!p.text) {
      await this.refreshCard(p, "⚠️ Nothing to send yet.");
      return "draft has no text";
    }
    if (!this.store.claimPending(p.id)) {
      return `draft is already ${this.store.getPending(p.id)?.status ?? "gone"}`;
    }
    try {
      const extra: Record<string, unknown> = {};
      if (p.reply_to_message_id) {
        extra.reply_parameters = { message_id: p.reply_to_message_id, allow_sending_without_reply: true };
      }
      if (p.business_connection_id) extra.business_connection_id = p.business_connection_id;
      // No parse_mode: the approved text is sent exactly as written.
      await this.tg.sendMessage(p.chat_id, p.text, extra);
    } catch (e) {
      const err = (e as Error).message;
      console.warn(`send of draft #${p.id} failed: ${err}`);
      this.store.updatePending(p.id, { status: "pending" });
      await this.refreshCard(this.store.getPending(p.id)!, `⚠️ Sending failed: ${esc(err)}`);
      return `sending failed: ${err}`;
    }
    this.store.updatePending(p.id, { status: "sent" });
    this.store.addHistory(p.chat_id, "assistant", p.text);
    if (this.store.getInt("editing") === p.id) this.store.set("editing", null);
    const note = by === "agent" ? "🤖 Confirmed by your agent (AGENT_ALLOW_SEND is on)." : null;
    await this.refreshCard(this.store.getPending(p.id)!, note);
    if (by === "agent") await this.notifyOwner(`🤖 Your agent sent draft #${p.id} to <code>${p.chat_id}</code>.`);
    return null;
  }

  private async replyNeeded(m: TgMessage, p: Pending): Promise<void> {
    if (!this.onReplyNeeded || (m.from && (m.from.is_bot || this.isOwner(m.from)))) return;
    const { username } = await this.me();
    const u = m.from;
    const sc = m.sender_chat;
    await this.onReplyNeeded({
      event: "reply_needed",
      bot: { id: this.settings.botId, username },
      chat: { id: m.chat.id, type: m.business_connection_id ? "business" : m.chat.type, title: chatTitle(m.chat) },
      sender: u ? { id: u.id, name: fullName(u), username: u.username ?? null }
        : sc ? { id: sc.id, name: sc.title ?? "", username: sc.username ?? null } : null,
      message_id: m.message_id,
      text: msgText(m).slice(0, MAX_QUOTE),
      draft_id: p.id,
      draft_text: p.text || null,
      date: m.date ? new Date(m.date * 1000).toISOString() : null,
    });
  }

  // ---- update dispatch ----------------------------------------------------------------------
  async handle(u: TgUpdate): Promise<void> {
    if (u.message) return this.onMessage(u.message);
    if (u.callback_query) return this.onCallback(u.callback_query);
    if (u.edited_message) return this.onEdited(u.edited_message);
    if (u.channel_post) return this.onChannelPost(u.channel_post);
    if (u.my_chat_member) return this.onMyMember(u.my_chat_member);
    if (u.chat_member) return this.onMember(u.chat_member);
    if (u.message_reaction) return this.onReaction(u.message_reaction);
    if (u.business_connection) return this.onBusinessConnection(u.business_connection);
    if (u.business_message) return this.onBusinessMessage(u.business_message);
  }

  private reply(m: TgMessage, text: string, html = true): Promise<TgMessage> {
    return this.tg.sendMessage(m.chat.id, text, html
      ? { parse_mode: "HTML", link_preview_options: { is_disabled: true } } : {});
  }

  async onMessage(m: TgMessage): Promise<void> {
    const isPrivate = m.chat.type === "private";
    const owner = this.isOwner(m.from);
    const text = m.text;
    const cmd = text?.startsWith("/") ? parseCommand(text) : null;

    // Ownership claim: /start <CLAIM_CODE> in private, only while nobody owns the bot.
    if (isPrivate && cmd?.cmd === "start" && cmd.args) {
      if (this.ownerId() === null && this.settings.claimCode && m.from && safeEqual(cmd.args, this.settings.claimCode)) {
        this.store.set("owner_id", m.from.id);
        console.log(`bot claimed by owner ${m.from.id}`);
        await this.reply(m, `🔐 You are now the owner of this bot (id <code>${m.from.id}</code>).\n\n${HELP}`);
        return;
      }
      if (owner) await this.reply(m, `👋 Hi, owner!\n\n${HELP}`);
      else await this.reportForeign(m);
      return;
    }

    if (isPrivate && owner && text !== undefined) {
      if (text.startsWith("/")) return this.ownerCommand(m, cmd);
      return this.ownerText(m, text);
    }

    if (text?.startsWith("/") && !owner) {
      this.store.touchChat(m.chat.id, chatTitle(m.chat), m.chat.type);
      const { username } = await this.me();
      if (isPrivate || (cmd?.target && cmd.target === (username ?? "").toLowerCase())) await this.reportForeign(m);
      return; // never executed, never answered
    }

    return this.incoming(m);
  }

  private async reportForeign(m: TgMessage): Promise<void> {
    await this.notifyOwner(`🚫 Ignored command from ${who(m.from)} in ${chatLabel(m.chat)}: ` +
      `<code>${esc(cut(m.text ?? "", 200))}</code>`);
  }

  private async ownerCommand(m: TgMessage, c: ReturnType<typeof parseCommand>): Promise<void> {
    const args = c?.args ?? "";
    switch (c?.cmd) {
      case "start":
      case "help":
        await this.reply(m, `👋 Hi, owner!\n\n${HELP}`);
        return;
      case "status": {
        const { username } = await this.me();
        const ownKey = this.setting("xai_api_key");
        await this.reply(m,
          `🤖 @${esc(username)} (<code>${this.settings.botId}</code>)\n` +
          `Owner: <code>${this.ownerId()}</code>\n` +
          `Mode: Cloudflare Worker\n` +
          `Auto-draft: ${this.autoDraft() ? "on" : "off"}\n` +
          `Group mode: ${this.groupMode()}\n` +
          `Grok model: ${esc(this.grok.model)}\n` +
          `xAI key: ${ownKey ? "own key" : this.grok.apiKey ? "server key" : "❌ none"}\n` +
          `Pending drafts: ${this.store.listPending().length}\n` +
          `System prompt: <i>${esc(cut(this.setting("system_prompt") || this.settings.systemPrompt, 300))}</i>`);
        return;
      }
      case "pending": {
        const items = this.store.listPending();
        if (!items.length) {
          await this.reply(m, "No drafts waiting for confirmation.");
          return;
        }
        for (const p of items.slice(-10)) {
          this.store.updatePending(p.id, { owner_card_message_id: null });
          await this.refreshCard(this.store.getPending(p.id)!);
        }
        return;
      }
      case "chats": {
        const chats = this.store.listChats();
        if (!chats.length) {
          await this.reply(m, "No chats yet.");
          return;
        }
        await this.reply(m, chats.slice(0, 50).map((c) =>
          `${c.active ? "🟢" : "⚪️"} <code>${c.chat_id}</code> ${esc(c.type)} ${esc(c.title ?? "")}`).join("\n"));
        return;
      }
      case "say": {
        const t = parseTarget(args);
        if (!t) {
          await this.reply(m, "Usage: /say <code>chat_id text</code>");
          return;
        }
        await this.createAndShowPending(`📤 <b>Outgoing message</b> → <code>${t[0]}</code>`,
          { chat_id: t[0], text: cut(t[1], MAX_DRAFT) });
        return;
      }
      case "draft": {
        const t = parseTarget(args);
        if (!t) {
          await this.reply(m, "Usage: /draft <code>chat_id what to write</code>");
          return;
        }
        await this.createAndShowPending(
          `📤 <b>Grok draft</b> → <code>${t[0]}</code>\nInstruction: <i>${esc(t[1])}</i>`,
          { chat_id: t[0], context: { kind: "instruction", text: t[1] }, auto_draft: true });
        return;
      }
      case "prompt": {
        if (!args) {
          await this.reply(m, "Usage: /prompt <code>text</code> or /prompt reset");
          return;
        }
        const value = args.toLowerCase() === "reset" ? null : args;
        this.store.set("system_prompt", value);
        await this.reply(m, value ? "✅ System prompt updated." : "✅ System prompt reset to default.");
        return;
      }
      case "autodraft": {
        const a = args.toLowerCase();
        if (a !== "on" && a !== "off") {
          await this.reply(m, "Usage: /autodraft on|off");
          return;
        }
        this.store.set("auto_draft", a === "on" ? 1 : 0);
        await this.reply(m, `✅ Auto-draft ${a}.`);
        return;
      }
      case "groupmode": {
        const a = args.toLowerCase();
        if (a !== "mentions" && a !== "all") {
          await this.reply(m, "Usage: /groupmode mentions|all");
          return;
        }
        this.store.set("group_mode", a);
        const extra = a === "all" ? "\nℹ️ To see every group message, disable privacy mode in @BotFather " +
          "(/setprivacy → Disable) or make the bot a group admin." : "";
        await this.reply(m, `✅ Group mode: ${a}.${extra}`);
        return;
      }
      case "setkey": {
        try {
          await this.tg.call("deleteMessage", { chat_id: m.chat.id, message_id: m.message_id });
        } catch {
          /* ignore */
        }
        if (!args) {
          await this.reply(m, "Usage: /setkey <code>xai-...</code> or /setkey clear");
          return;
        }
        const clear = args.toLowerCase() === "clear";
        this.store.set("xai_api_key", clear ? null : args);
        await this.reply(m, clear ? "✅ xAI key removed." : "✅ xAI key saved (message deleted).");
        return;
      }
      case "clear":
        this.store.clearHistory();
        await this.reply(m, "🧹 Conversation history cleared.");
        return;
      case "cancel":
        this.store.set("editing", null);
        await this.reply(m, "OK, cancelled.");
        return;
      default:
        await this.reply(m, "Unknown command. /help");
    }
  }

  private async ownerText(m: TgMessage, text: string): Promise<void> {
    const editing = this.store.getInt("editing");
    if (editing) {
      const p = this.store.getPending(editing);
      this.store.set("editing", null);
      if (p && p.status === "pending") {
        this.store.updatePending(p.id, { text: cut(text, MAX_DRAFT), owner_card_message_id: null });
        await this.refreshCard(this.store.getPending(p.id)!);
        return;
      }
    }
    // Private chat between the owner and Grok (answers go only to the owner).
    this.store.addHistory(m.chat.id, "user", text, "owner");
    const msgs: ChatMessage[] = [{ role: "system", content: "You are a helpful personal assistant for the bot owner." },
      ...this.historyMessages(m.chat.id)];
    try {
      await this.tg.call("sendChatAction", { chat_id: m.chat.id, action: "typing" });
    } catch {
      /* ignore */
    }
    let answer: string;
    try {
      answer = await this.grok.chat(msgs, this.setting("xai_api_key"));
    } catch (e) {
      if (!(e instanceof GrokError)) throw e;
      await this.reply(m, `⚠️ ${esc(e.message)}`);
      return;
    }
    this.store.addHistory(m.chat.id, "assistant", answer);
    for (let i = 0; i < answer.length; i += 4000) await this.reply(m, answer.slice(i, i + 4000), false);
  }

  private async addressedToBot(m: TgMessage): Promise<boolean> {
    if (m.chat.type === "private" || this.groupMode() === "all") return true;
    const me = await this.me();
    if (m.reply_to_message?.from?.id === me.id) return true;
    const uname = (me.username ?? "").toLowerCase();
    const text = m.text ?? m.caption ?? "";
    for (const ent of m.entities ?? m.caption_entities ?? []) {
      // Entity offsets are in UTF-16 code units, like JavaScript strings.
      if (ent.type === "mention" && uname && text.substr(ent.offset, ent.length).toLowerCase() === `@${uname}`) return true;
      if (ent.type === "text_mention" && ent.user?.id === me.id) return true;
    }
    return false;
  }

  private async incoming(m: TgMessage): Promise<void> {
    this.store.touchChat(m.chat.id, chatTitle(m.chat), m.chat.type);
    const author = m.from ? fullName(m.from) : m.sender_chat?.title ?? "?";
    const text = msgText(m);
    this.store.addHistory(m.chat.id, "user", text, author, Math.max(50, this.settings.historyLimit));
    if (this.isOwner(m.from) && m.chat.type === "private") return; // owner DM without text
    if (!(await this.addressedToBot(m))) return;
    const where = m.chat.type === "private" ? "💬 <b>Direct message</b>" : `📣 <b>Mention</b> in ${chatLabel(m.chat)}`;
    const header = `${where}\nFrom: ${who(m.from)}\n<blockquote>${esc(cut(text, MAX_QUOTE))}</blockquote>`;
    const p = await this.createAndShowPending(header, { chat_id: m.chat.id, reply_to: m.message_id });
    await this.replyNeeded(m, p);
  }

  async onCallback(cq: TgCallbackQuery): Promise<void> {
    const answer = (text?: string, alert = false) =>
      this.tg.call("answerCallbackQuery", { callback_query_id: cq.id, ...(text ? { text, show_alert: alert } : {}) })
        .catch(() => undefined);
    if (!this.isOwner(cq.from)) {
      await answer(); // silently ignore non-owners
      return;
    }
    const data = cq.data ?? "";
    if (data.startsWith("leave:")) {
      const chatId = Number(data.slice(6));
      try {
        await this.tg.call("leaveChat", { chat_id: chatId });
        this.store.touchChat(chatId, null, "group", false);
        await answer("Left the chat");
        if (cq.message) {
          await this.tg.call("editMessageReplyMarkup", {
            chat_id: cq.message.chat.id, message_id: cq.message.message_id, reply_markup: { inline_keyboard: [] },
          }).catch(() => undefined);
        }
      } catch (e) {
        await answer(`Failed: ${(e as Error).message}`, true);
      }
      return;
    }
    const m = /^p:(send|drop|regen|edit|[a-z]+):(\d+)$/.exec(data);
    let p = m ? this.store.getPending(Number(m[2])) : null;
    if (!m || !p) {
      await answer("Unknown draft");
      return;
    }
    if (p.status !== "pending") {
      await answer(`Already ${p.status}`);
      return;
    }
    if (cq.message && !p.owner_card_message_id) {
      this.store.updatePending(p.id, { owner_card_message_id: cq.message.message_id });
      p = this.store.getPending(p.id)!;
    }
    switch (m[1]) {
      case "send":
        await answer("Sending…");
        await this.sendPending(p);
        return;
      case "drop":
        this.store.updatePending(p.id, { status: "discarded" });
        if (this.store.getInt("editing") === p.id) this.store.set("editing", null);
        await answer("Discarded");
        await this.refreshCard(this.store.getPending(p.id)!);
        return;
      case "regen":
        await answer("Asking Grok…");
        try {
          this.store.updatePending(p.id, { text: await this.generateDraft(p) });
          await this.refreshCard(this.store.getPending(p.id)!);
        } catch (e) {
          if (!(e instanceof GrokError)) throw e;
          await this.refreshCard(p, `⚠️ Grok error: ${esc(e.message)}`);
        }
        return;
      case "edit":
        this.store.set("editing", p.id);
        await answer();
        await this.notifyOwner(`✏️ Send me the new text for draft #${p.id} ` +
          `(it will be shown again for confirmation). /cancel to stop.`);
        return;
      default:
        await answer("Unknown action");
    }
  }

  private async onEdited(m: TgMessage): Promise<void> {
    if (this.isOwner(m.from) && m.chat.type === "private") return;
    if (await this.addressedToBot(m)) {
      await this.notifyOwner(`✏️ <b>Message edited</b> in ${chatLabel(m.chat)} by ${who(m.from)}:` +
        `\n<blockquote>${esc(cut(msgText(m), MAX_QUOTE))}</blockquote>`);
    }
  }

  private async onChannelPost(m: TgMessage): Promise<void> {
    this.store.touchChat(m.chat.id, m.chat.title ?? null, m.chat.type);
    await this.notifyOwner(`📢 <b>Channel post</b> in ${chatLabel(m.chat)}:\n` +
      `<blockquote>${esc(cut(msgText(m), MAX_QUOTE))}</blockquote>`);
  }

  private async onMyMember(u: TgChatMemberUpdated): Promise<void> {
    const nw = u.new_chat_member.status;
    const old = u.old_chat_member.status;
    const active = ACTIVE.has(nw);
    if (u.chat.type === "private") {
      if (!this.isOwner(u.from)) {
        await this.notifyOwner(`👤 ${who(u.from)} ${active ? "▶️ started the bot" : "⛔️ blocked the bot"}.`);
      }
      return;
    }
    this.store.touchChat(u.chat.id, u.chat.title ?? null, u.chat.type, active);
    let what: string;
    let kb: InlineKeyboard | undefined;
    if (active && (old === "left" || old === "kicked")) {
      what = "➕ <b>Bot added</b> to";
      if (!this.isOwner(u.from)) {
        kb = { inline_keyboard: [[{ text: "🚪 Leave this chat", callback_data: `leave:${u.chat.id}` }]] };
      }
    } else if (!active) {
      what = "➖ <b>Bot removed</b> from";
    } else {
      what = `🔧 <b>Bot rights changed</b> (${old} → ${nw}) in`;
    }
    await this.notifyOwner(`${what} ${chatLabel(u.chat)} by ${who(u.from)}.`, kb);
  }

  private async onMember(u: TgChatMemberUpdated): Promise<void> {
    await this.notifyOwner(`👥 Member update in ${chatLabel(u.chat)}: ${who(u.new_chat_member.user)} ` +
      `${u.old_chat_member.status} → ${u.new_chat_member.status}.`);
  }

  private async onReaction(u: TgReactionUpdated): Promise<void> {
    const emojis = u.new_reaction.map((r) => r.emoji ?? "★").join(" ") || "(removed)";
    await this.notifyOwner(`❤️ Reaction ${esc(emojis)} by ${who(u.user)} on message ${u.message_id} ` +
      `in ${chatLabel(u.chat)}.`);
  }

  private async onBusinessConnection(bc: TgBusinessConnection): Promise<void> {
    const ok = this.isOwner(bc.user);
    this.store.set(`bc:${bc.id}`, ok && bc.is_enabled ? 1 : null);
    if (!ok) {
      console.warn(`ignoring business connection from non-owner ${bc.user.id}`);
      return;
    }
    const state = bc.is_enabled ? "connected ✅" : "disconnected ⛔️";
    await this.notifyOwner(`💼 Telegram Business ${state}. I'll draft replies to your private chats; ` +
      `nothing is sent without your confirmation.`);
  }

  /** Business connections are honoured only when they belong to the owner's account. */
  private async businessAllowed(id: string | undefined): Promise<boolean> {
    if (!id) return false;
    const cached = this.store.get(`bc:${id}`);
    if (cached === "1") return true;
    try {
      const bc = await this.tg.call<TgBusinessConnection>("getBusinessConnection", { business_connection_id: id });
      const ok = this.isOwner(bc.user);
      if (ok) this.store.set(`bc:${id}`, 1);
      return ok;
    } catch {
      return false;
    }
  }

  private async onBusinessMessage(m: TgMessage): Promise<void> {
    if (!(await this.businessAllowed(m.business_connection_id))) {
      console.warn("ignoring business message from a connection that is not the owner's");
      return;
    }
    this.store.touchChat(m.chat.id, fullName(m.chat) || null, "business");
    const author = m.from ? fullName(m.from) : "?";
    const owner = this.isOwner(m.from);
    this.store.addHistory(m.chat.id, owner ? "assistant" : "user", msgText(m), author);
    if (owner) return; // the owner wrote it themselves
    const header = `💼 <b>Business chat</b> message\nFrom: ${who(m.from)}\n` +
      `<blockquote>${esc(cut(msgText(m), MAX_QUOTE))}</blockquote>`;
    const p = await this.createAndShowPending(header, {
      chat_id: m.chat.id, reply_to: m.message_id, business_connection_id: m.business_connection_id,
    });
    await this.replyNeeded(m, p);
  }
}
