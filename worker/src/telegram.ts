/** Minimal Telegram Bot API client and the update types this Worker reads. */
import { redact } from "./config";

export interface TgUser {
  id: number;
  is_bot?: boolean;
  first_name?: string;
  last_name?: string;
  username?: string;
}

export interface TgChat {
  id: number;
  type: "private" | "group" | "supergroup" | "channel" | string;
  title?: string;
  username?: string;
  first_name?: string;
  last_name?: string;
}

export interface TgEntity {
  type: string;
  offset: number;
  length: number;
  user?: TgUser;
}

export interface TgMessage {
  message_id: number;
  date?: number;
  chat: TgChat;
  from?: TgUser;
  sender_chat?: TgChat;
  text?: string;
  caption?: string;
  entities?: TgEntity[];
  caption_entities?: TgEntity[];
  reply_to_message?: TgMessage;
  business_connection_id?: string;
  [key: string]: unknown;
}

export interface TgCallbackQuery {
  id: string;
  from: TgUser;
  message?: TgMessage;
  data?: string;
}

export interface TgChatMemberUpdated {
  chat: TgChat;
  from: TgUser;
  old_chat_member: { status: string; user: TgUser };
  new_chat_member: { status: string; user: TgUser };
}

export interface TgReactionUpdated {
  chat: TgChat;
  message_id: number;
  user?: TgUser;
  new_reaction: { type: string; emoji?: string }[];
}

export interface TgBusinessConnection {
  id: string;
  user: TgUser;
  is_enabled: boolean;
}

export interface TgUpdate {
  update_id: number;
  message?: TgMessage;
  edited_message?: TgMessage;
  channel_post?: TgMessage;
  callback_query?: TgCallbackQuery;
  my_chat_member?: TgChatMemberUpdated;
  chat_member?: TgChatMemberUpdated;
  message_reaction?: TgReactionUpdated;
  business_connection?: TgBusinessConnection;
  business_message?: TgMessage;
  [key: string]: unknown;
}

/** Updates the Worker asks Telegram for (same set the polling app handles). */
export const ALLOWED_UPDATES = [
  "message", "edited_message", "channel_post", "callback_query", "my_chat_member", "chat_member",
  "message_reaction", "business_connection", "business_message",
];

export class TelegramError extends Error {}

export type InlineKeyboard = { inline_keyboard: { text: string; callback_data: string }[][] };

export class Telegram {
  constructor(private token: string, private fetcher: typeof fetch = (...a) => fetch(...a)) {}

  async call<T = unknown>(method: string, params: Record<string, unknown> = {}): Promise<T> {
    let res: Response;
    try {
      res = await this.fetcher(`https://api.telegram.org/bot${this.token}/${method}`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(params),
        signal: AbortSignal.timeout(30_000),
      });
    } catch (e) {
      throw new TelegramError(redact(`${method}: ${String(e)}`, this.token));
    }
    let data: { ok?: boolean; result?: T; description?: string } = {};
    try {
      data = await res.json();
    } catch {
      /* non-JSON answer */
    }
    if (!res.ok || !data.ok) {
      throw new TelegramError(redact(`${method}: ${data.description ?? `HTTP ${res.status}`}`, this.token));
    }
    return data.result as T;
  }

  sendMessage(chatId: number, text: string, extra: Record<string, unknown> = {}): Promise<TgMessage> {
    return this.call<TgMessage>("sendMessage", { chat_id: chatId, text, ...extra });
  }
}
