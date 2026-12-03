/**
 * The round this browser sent most recently, kept in localStorage while it runs.
 *
 * A round now survives a closed or reloaded tab, but the author's own message is only
 * written to the chat history when the round ends. After a reload the chat panel finds the
 * run through its status; this record lets it show the message that started it. One record
 * at most; storage failures are ignored (the round simply shows without the message).
 */

const PENDING_AGENT_RUN_KEY = "zenstory_pending_agent_run";

/** A record this old cannot belong to a live round (the server caps a round at 13 minutes). */
export const PENDING_AGENT_RUN_MAX_AGE_MS = 30 * 60 * 1000;

export interface PendingAgentRun {
  userId: string;
  projectId: string;
  /** The round's client run token (matches `run.client_run_token` in the run status). */
  token: string;
  message: string;
  startedAt: number;
}

export function readPendingAgentRun(): PendingAgentRun | null {
  try {
    const raw = localStorage.getItem(PENDING_AGENT_RUN_KEY);
    if (!raw) return null;
    const record = JSON.parse(raw) as Partial<PendingAgentRun> | null;
    if (
      !record ||
      typeof record.userId !== "string" ||
      typeof record.projectId !== "string" ||
      typeof record.token !== "string" ||
      typeof record.message !== "string" ||
      typeof record.startedAt !== "number"
    ) {
      localStorage.removeItem(PENDING_AGENT_RUN_KEY);
      return null;
    }
    return record as PendingAgentRun;
  } catch {
    // 存储不可用或内容损坏：当作没有记录
    return null;
  }
}

export function writePendingAgentRun(record: PendingAgentRun): void {
  try {
    localStorage.setItem(PENDING_AGENT_RUN_KEY, JSON.stringify(record));
  } catch {
    // 存储不可用或已满：刷新后只是看不到自己的那条消息
  }
}

/** Remove the record; with `token`, only when it still belongs to that round. */
export function clearPendingAgentRun(token?: string): void {
  try {
    if (token !== undefined && readPendingAgentRun()?.token !== token) return;
    localStorage.removeItem(PENDING_AGENT_RUN_KEY);
  } catch {
    // 存储不可用：没有可清的
  }
}

export function isPendingAgentRunExpired(record: PendingAgentRun, now: number = Date.now()): boolean {
  return now - record.startedAt > PENDING_AGENT_RUN_MAX_AGE_MS;
}
