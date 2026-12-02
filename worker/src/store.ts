/** Durable Object SQLite storage: owner and settings, drafts, chat history, chats, update queue. */

const SCHEMA = `
CREATE TABLE IF NOT EXISTS meta (
  key   TEXT PRIMARY KEY,
  value TEXT
);
CREATE TABLE IF NOT EXISTS updates (
  update_id INTEGER PRIMARY KEY,
  body      TEXT NOT NULL,
  attempts  INTEGER NOT NULL DEFAULT 0,
  received  REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS pending (
  id                     INTEGER PRIMARY KEY AUTOINCREMENT,
  chat_id                INTEGER NOT NULL,
  reply_to_message_id    INTEGER,
  business_connection_id TEXT,
  text                   TEXT NOT NULL DEFAULT '',
  context                TEXT,
  header                 TEXT,
  status                 TEXT NOT NULL DEFAULT 'pending',
  owner_card_message_id  INTEGER,
  created_at             REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS history (
  id      INTEGER PRIMARY KEY AUTOINCREMENT,
  chat_id INTEGER NOT NULL,
  role    TEXT NOT NULL,
  author  TEXT,
  text    TEXT NOT NULL,
  ts      REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_history ON history(chat_id, id);
CREATE TABLE IF NOT EXISTS chats (
  chat_id   INTEGER PRIMARY KEY,
  title     TEXT,
  type      TEXT,
  active    INTEGER NOT NULL DEFAULT 1,
  last_seen REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS webhook_log (
  ts REAL NOT NULL
);
`;

export interface Pending {
  id: number;
  chat_id: number;
  reply_to_message_id: number | null;
  business_connection_id: string | null;
  text: string;
  context: string | null;
  header: string | null;
  status: "pending" | "sending" | "sent" | "discarded" | "failed";
  owner_card_message_id: number | null;
  created_at: number;
}

export interface HistoryRow {
  role: "user" | "assistant";
  author: string | null;
  text: string;
  ts: number;
}

export interface ChatRow {
  chat_id: number;
  title: string | null;
  type: string | null;
  active: number;
  last_seen: number;
}

type Row = Record<string, SqlStorageValue>;
const now = () => Date.now() / 1000;

export class Store {
  constructor(private sql: SqlStorage) {
    this.sql.exec(SCHEMA);
  }

  private all<T>(query: string, ...args: SqlStorageValue[]): T[] {
    return this.sql.exec<Row>(query, ...args).toArray() as unknown as T[];
  }

  private first<T>(query: string, ...args: SqlStorageValue[]): T | null {
    return (this.all<T>(query, ...args)[0] ?? null) as T | null;
  }

  // ---- meta (owner, settings, cached bot identity) -----------------------
  get(key: string): string | null {
    return this.first<{ value: string | null }>("SELECT value FROM meta WHERE key=?", key)?.value ?? null;
  }

  set(key: string, value: string | number | null): void {
    if (value === null) this.sql.exec("DELETE FROM meta WHERE key=?", key);
    else this.sql.exec("INSERT INTO meta(key, value) VALUES(?, ?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
      key, String(value));
  }

  getInt(key: string): number | null {
    const v = this.get(key);
    return v === null ? null : Number(v);
  }

  // ---- update queue --------------------------------------------------------
  enqueue(updateId: number, body: string): boolean {
    return this.sql.exec("INSERT OR IGNORE INTO updates(update_id, body, received) VALUES(?,?,?)",
      updateId, body, now()).rowsWritten > 0;
  }

  queued(limit = 50): { update_id: number; body: string; attempts: number }[] {
    return this.all("SELECT update_id, body, attempts FROM updates ORDER BY update_id LIMIT ?", limit);
  }

  bumpAttempt(updateId: number): void {
    this.sql.exec("UPDATE updates SET attempts = attempts + 1 WHERE update_id=?", updateId);
  }

  dequeue(updateId: number): void {
    this.sql.exec("DELETE FROM updates WHERE update_id=?", updateId);
  }

  // ---- drafts ----------------------------------------------------------------
  addPending(p: { chat_id: number; text?: string; reply_to_message_id?: number | null;
    business_connection_id?: string | null; context?: string; header?: string }): Pending {
    const row = this.first<{ id: number }>(
      "INSERT INTO pending(chat_id, reply_to_message_id, business_connection_id, text, context, header, created_at) " +
      "VALUES(?,?,?,?,?,?,?) RETURNING id",
      p.chat_id, p.reply_to_message_id ?? null, p.business_connection_id ?? null, p.text ?? "",
      p.context ?? null, p.header ?? null, now());
    return this.getPending(row!.id)!;
  }

  getPending(id: number): Pending | null {
    return this.first<Pending>("SELECT * FROM pending WHERE id=?", id);
  }

  listPending(): Pending[] {
    return this.all<Pending>("SELECT * FROM pending WHERE status='pending' ORDER BY id");
  }

  listDrafts(status: string | null, limit: number): Pending[] {
    return status
      ? this.all<Pending>("SELECT * FROM pending WHERE status=? ORDER BY id DESC LIMIT ?", status, limit)
      : this.all<Pending>("SELECT * FROM pending ORDER BY id DESC LIMIT ?", limit);
  }

  updatePending(id: number, fields: Partial<Pick<Pending, "text" | "status" | "owner_card_message_id">>): void {
    const keys = Object.keys(fields).filter((k) => ["text", "status", "owner_card_message_id"].includes(k));
    if (!keys.length) return;
    this.sql.exec(`UPDATE pending SET ${keys.map((k) => `${k}=?`).join(", ")} WHERE id=?`,
      ...keys.map((k) => (fields as Record<string, SqlStorageValue>)[k] ?? null), id);
  }

  /** Atomically move a draft from 'pending' to 'sending'. Only one caller can win. */
  claimPending(id: number): boolean {
    return this.sql.exec("UPDATE pending SET status='sending' WHERE id=? AND status='pending'", id).rowsWritten === 1;
  }

  pruneDrafts(olderThanDays = 30): void {
    this.sql.exec("DELETE FROM pending WHERE status != 'pending' AND created_at < ?", now() - olderThanDays * 86400);
  }

  // ---- history and chats ------------------------------------------------------
  addHistory(chatId: number, role: "user" | "assistant", text: string, author: string | null = null, keep = 50): void {
    this.sql.exec("INSERT INTO history(chat_id, role, author, text, ts) VALUES(?,?,?,?,?)", chatId, role, author, text, now());
    this.sql.exec("DELETE FROM history WHERE chat_id=? AND id NOT IN " +
      "(SELECT id FROM history WHERE chat_id=? ORDER BY id DESC LIMIT ?)", chatId, chatId, keep);
  }

  getHistory(chatId: number, limit: number): HistoryRow[] {
    return this.all<HistoryRow>("SELECT role, author, text, ts FROM history WHERE chat_id=? ORDER BY id DESC LIMIT ?",
      chatId, limit).reverse();
  }

  clearHistory(): void {
    this.sql.exec("DELETE FROM history");
  }

  touchChat(chatId: number, title: string | null, type: string, active = true): void {
    this.sql.exec("INSERT INTO chats(chat_id, title, type, active, last_seen) VALUES(?,?,?,?,?) " +
      "ON CONFLICT(chat_id) DO UPDATE SET title=excluded.title, type=excluded.type, active=excluded.active, " +
      "last_seen=excluded.last_seen", chatId, title, type, active ? 1 : 0, now());
  }

  listChats(): ChatRow[] {
    return this.all<ChatRow>("SELECT chat_id, title, type, active, last_seen FROM chats ORDER BY last_seen DESC");
  }

  hasChat(chatId: number): boolean {
    return this.first("SELECT 1 AS x FROM chats WHERE chat_id=?", chatId) !== null;
  }

  // ---- outbound webhook rate limit -------------------------------------------------
  /** Record one webhook post if fewer than `max` were posted in the last hour. */
  allowWebhook(max: number): boolean {
    const t = now();
    this.sql.exec("DELETE FROM webhook_log WHERE ts < ?", t - 3600);
    const n = this.first<{ n: number }>("SELECT COUNT(*) AS n FROM webhook_log")!.n;
    if (n >= max) return false;
    this.sql.exec("INSERT INTO webhook_log(ts) VALUES(?)", t);
    return true;
  }
}
