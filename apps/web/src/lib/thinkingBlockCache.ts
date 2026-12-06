/**
 * Bounded in-memory LRU cache for lazily fetched historical thinking blocks
 * (`GET /api/v1/chat/messages/{message_id}/thinking`), with in-flight request
 * deduplication and explicit purge on logout / account switch.
 *
 * Kept separate from `chatApi.ts` so `AuthContext` can clear it on account
 * transitions without coupling to chat API mocks.
 *
 * @module lib/thinkingBlockCache
 */

/** A single historical thinking block returned by GET /api/v1/chat/messages/{id}/thinking. */
export interface ChatMessageThinkingBlock {
  index: number;
  id?: string;
  content: string;
}

const THINKING_CACHE_MAX_MESSAGES = 64;
const thinkingBlockCache = new Map<string, ChatMessageThinkingBlock[]>();
const inFlightThinkingRequests = new Map<string, Promise<ChatMessageThinkingBlock[]>>();
let cacheEpoch = 0;

/**
 * Purge cached lazy-loaded historical thinking blocks (called on logout / account switch).
 */
export function clearThinkingBlockCache(): void {
  cacheEpoch += 1;
  thinkingBlockCache.clear();
  inFlightThinkingRequests.clear();
}

/**
 * Read cached thinking blocks for a message (if already fetched in this session).
 */
export function getCachedMessageThinkingBlocks(
  messageId: string,
): ChatMessageThinkingBlock[] | undefined {
  const cached = thinkingBlockCache.get(messageId);
  if (!cached) return undefined;
  thinkingBlockCache.delete(messageId);
  thinkingBlockCache.set(messageId, cached);
  return cached;
}

/**
 * Store fetched thinking blocks for a message under bounded LRU capacity.
 */
export function setCachedMessageThinkingBlocks(
  messageId: string,
  blocks: ChatMessageThinkingBlock[],
): void {
  thinkingBlockCache.delete(messageId);
  while (thinkingBlockCache.size >= THINKING_CACHE_MAX_MESSAGES) {
    const oldestKey = thinkingBlockCache.keys().next().value;
    if (oldestKey === undefined) break;
    thinkingBlockCache.delete(oldestKey);
  }
  thinkingBlockCache.set(messageId, blocks);
}

/**
 * Deduplicate in-flight thinking fetches per message ID.
 */
export function getOrStartThinkingBlockFetch(
  messageId: string,
  fetcher: () => Promise<ChatMessageThinkingBlock[]>,
): Promise<ChatMessageThinkingBlock[]> {
  const cached = getCachedMessageThinkingBlocks(messageId);
  if (cached) return Promise.resolve(cached);

  const pending = inFlightThinkingRequests.get(messageId);
  if (pending) return pending;

  const requestEpoch = cacheEpoch;
  const request = fetcher()
    .then((blocks) => {
      if (requestEpoch === cacheEpoch) {
        setCachedMessageThinkingBlocks(messageId, blocks);
      }
      return blocks;
    })
    .finally(() => {
      if (inFlightThinkingRequests.get(messageId) === request) {
        inFlightThinkingRequests.delete(messageId);
      }
    });

  inFlightThinkingRequests.set(messageId, request);
  return request;
}
