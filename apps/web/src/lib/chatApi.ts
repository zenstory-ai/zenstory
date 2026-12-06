/**
 * Chat session API client.
 *
 * Provides functions for managing chat sessions and messages with the backend.
 * This module handles:
 * - Recent message loading
 * - New session creation
 * - Assistant message feedback submission
 *
 * Note: This file intentionally uses the shared apiClient to:
 * - Automatically attach Authorization header
 * - Refresh token on 401 and retry once
 */

import { api } from "./apiClient";
import { getLocale, type SupportedLocale } from "./i18n-helpers";
import {
  clearThinkingBlockCache,
  getCachedMessageThinkingBlocks,
  getOrStartThinkingBlockFetch,
  type ChatMessageThinkingBlock,
} from "./thinkingBlockCache";

export {
  clearThinkingBlockCache,
  getCachedMessageThinkingBlocks,
  type ChatMessageThinkingBlock,
};

const DEFAULT_NEW_CHAT_TITLES: Record<SupportedLocale, string> = {
  zh: "新对话",
  "zh-TW": "新對話",
  en: "New Chat",
  id: "Obrolan Baru",
  pt: "Nova conversa",
  es: "Nuevo Chat",
  ja: "新しいチャット",
  ko: "새 대화",
  vi: "Cuộc trò chuyện mới",
};

/**
 * Represents a single message in a chat session.
 *
 * Messages can have different roles (user, assistant, system, tool) and may
 * contain tool execution data when the AI calls backend tools.
 */
export interface ChatMessage {
  /** Unique identifier for the message */
  id: string;
  /** ID of the chat session this message belongs to */
  session_id: string;
  /** Role of the message sender */
  role: "user" | "assistant" | "system" | "tool";
  /** Text content of the message */
  content: string;
  /** Serialized tool calls data (JSON string) if AI invoked tools */
  tool_calls?: string | null;
  /** ID of the tool call this message is responding to (for tool role) */
  tool_call_id?: string | null;
  /** Additional metadata as JSON string */
  metadata?: string | null;
  /** UTC timestamp when the message was created */
  created_at: string;
}

/** Feedback vote direction for assistant messages. */
export type MessageFeedbackVote = "up" | "down";

/** Request payload for submitting message feedback. */
export interface MessageFeedbackPayload {
  /** Required vote value */
  vote: MessageFeedbackVote;
  /** Optional preset reason key */
  preset?: string;
  /** Optional free-form comment */
  comment?: string;
}

/** Persisted feedback content stored with a chat message. */
export interface MessageFeedbackData {
  vote: MessageFeedbackVote;
  preset?: string | null;
  comment?: string | null;
  updated_at?: string | null;
}

/** Response returned by message feedback API. */
export interface MessageFeedbackResponse {
  message_id: string;
  feedback: MessageFeedbackData;
  updated_at: string;
}

/**
 * Represents a chat session associated with a project.
 *
 * Each project has one active chat session at a time. Creating a new session
 * deactivates the previous one.
 */
export interface ChatSession {
  /** Unique identifier for the session */
  id: string;
  /** ID of the user who owns this session */
  user_id: string;
  /** ID of the project this session belongs to */
  project_id: string;
  /** Display title for the chat session */
  title: string;
  /** Whether this is the currently active session for the project */
  is_active: boolean;
  /** Total number of messages in this session */
  message_count: number;
  /** UTC timestamp when the session was created */
  created_at: string;
  /** UTC timestamp when the session was last updated */
  updated_at: string;
}

/** Options for loading recent chat messages with cursor & lazy thinking controls. */
export interface GetRecentMessagesOptions {
  /** Optional AbortSignal for request cancellation */
  signal?: AbortSignal;
  /** Optional backend message ID to retrieve from the active session */
  messageId?: string;
  /** Cursor: load messages strictly older than this backend message ID */
  beforeId?: string;
  /** Cursor: load messages strictly newer than this backend message ID */
  afterId?: string;
  /** Whether to include full historical thinking bodies (defaults to false for lazy expand) */
  includeThinking?: boolean;
}

/** Response returned by GET /api/v1/chat/messages/{id}/thinking. */
export interface ChatMessageThinkingResponse {
  message_id: string;
  thinking_blocks: ChatMessageThinkingBlock[];
}

/**
 * Get recent messages for a project's chat session.
 *
 * Retrieves the most recent messages, useful for loading chat history
 * on component mount. Supports cancellation via AbortSignal and cursor
 * pagination (`beforeId` / `afterId`). Defaults `include_thinking=false`
 * so historical thinking blocks are fetched lazily on expand.
 *
 * @param projectId - UUID of the project to get messages for
 * @param limit - Maximum number of recent messages to retrieve (default: 20)
 * @param signalOrOptions - Optional AbortSignal or cursor/thinking options object
 * @param messageId - Optional backend message ID to retrieve from the active session
 * @returns Promise resolving to array of recent chat messages
 */
export async function getRecentMessages(
  projectId: string,
  limit: number = 20,
  signalOrOptions?: AbortSignal | GetRecentMessagesOptions,
  messageId?: string,
): Promise<ChatMessage[]> {
  const isOptionsObject =
    Boolean(signalOrOptions) &&
    typeof signalOrOptions === "object" &&
    !(signalOrOptions instanceof AbortSignal);
  const opts: GetRecentMessagesOptions = isOptionsObject
    ? (signalOrOptions as GetRecentMessagesOptions)
    : {
        signal: signalOrOptions as AbortSignal | undefined,
        messageId,
      };
  const params = new URLSearchParams({
    limit: limit.toString(),
    include_thinking: String(opts.includeThinking ?? false),
  });
  const effectiveMessageId = opts.messageId ?? messageId;
  if (effectiveMessageId) {
    params.set("message_id", effectiveMessageId);
  }
  if (opts.beforeId) {
    params.set("before_id", opts.beforeId);
  }
  if (opts.afterId) {
    params.set("after_id", opts.afterId);
  }
  return api.get<ChatMessage[]>(
    `/api/v1/chat/session/${projectId}/recent?${params}`,
    opts.signal ? { signal: opts.signal } : undefined,
  );
}

/**
 * Fetch full thinking blocks for a historical assistant message on demand.
 */
export async function getMessageThinking(
  messageId: string,
  signal?: AbortSignal,
): Promise<ChatMessageThinkingResponse> {
  return api.get<ChatMessageThinkingResponse>(
    `/api/v1/chat/messages/${encodeURIComponent(messageId)}/thinking`,
    signal ? { signal } : undefined,
  );
}

/**
 * Fetch and cache thinking blocks for a message with in-flight request deduplication.
 */
export async function fetchMessageThinkingBlocks(
  messageId: string,
): Promise<ChatMessageThinkingBlock[]> {
  return getOrStartThinkingBlockFetch(messageId, async () => {
    const response = await chatApi.getMessageThinking(messageId);
    return Array.isArray(response?.thinking_blocks) ? response.thinking_blocks : [];
  });
}

/**
 * Create a new chat session for a project.
 *
 * Creates a fresh session and deactivates the current one. The new session
 * will have a default title ("New Chat" or "新对话") if none is provided,
 * localized based on the current language setting.
 *
 * @param projectId - UUID of the project to create session for
 * @param title - Optional title for the new session
 * @returns Promise resolving to the newly created chat session
 */
export async function createNewSession(
  projectId: string,
  title?: string,
): Promise<ChatSession> {
  const locale = getLocale();
  const defaultTitle = DEFAULT_NEW_CHAT_TITLES[locale] ?? DEFAULT_NEW_CHAT_TITLES.en;
  const finalTitle = title || defaultTitle;
  const params = new URLSearchParams({ title: finalTitle });
  return api.post<ChatSession>(`/api/v1/chat/session/${projectId}/new?${params}`);
}

/**
 * Submit thumbs-up / thumbs-down feedback for a chat assistant message.
 *
 * @param messageId - Backend chat message ID
 * @param payload - Feedback payload
 * @returns Promise resolving to updated feedback result
 */
export async function submitMessageFeedback(
  messageId: string,
  payload: MessageFeedbackPayload,
): Promise<MessageFeedbackResponse> {
  return api.post<MessageFeedbackResponse>(`/api/v1/chat/messages/${messageId}/feedback`, payload);
}

export const chatApi = {
  getRecentMessages,
  getMessageThinking,
  createNewSession,
  submitMessageFeedback,
};
