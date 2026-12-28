import type { StreamRenderItem } from '../hooks/useChatStreaming';
import type { ToolCall } from '../types';
import { formatHandoffMessage } from './agentDisplayName';
import { parseIterationExhaustedFiles } from './chatRoundEnd';

/** Matches server PERSISTED_THINKING_MAX_CHARS so long sessions never retain 200 KB thinking strings in RAM. */
export const PERSISTED_THINKING_MAX_CHARS = 8000;
const THINKING_TRUNCATION_MARKER = '\n…';

/**
 * A finished reply keeps what the round did (tools, text, status) but not the
 * lines that only said it was still working (「正在组装上下文… / 正在思考…」).
 */
export function dropProgressOnlyItems(items: StreamRenderItem[]): StreamRenderItem[] {
  return items.filter(item => !item.transient);
}

/**
 * Trim settled live `thinking_content` strings in client RAM after a stream
 * completes & persists, matching the server's 8000-char persisted cap.
 */
export function trimFinishedThinkingItems(
  items: StreamRenderItem[],
  maxChars: number = PERSISTED_THINKING_MAX_CHARS,
): StreamRenderItem[] {
  let thinkingCursor = 0;
  return items.map((item) => {
    if (item.type !== 'thinking_content') return item;
    const blockIndex = item.thinkingBlockIndex ?? thinkingCursor++;
    const content = item.content ?? '';
    if (content.length <= maxChars) {
      return item.thinkingBlockIndex === blockIndex
        ? item
        : { ...item, thinkingBlockIndex: blockIndex };
    }
    const keepLen = Math.max(0, maxChars - THINKING_TRUNCATION_MARKER.length);
    return {
      ...item,
      thinkingBlockIndex: blockIndex,
      thinkingCharCount: item.thinkingCharCount ?? content.length,
      content: `${content.slice(0, keepLen)}${THINKING_TRUNCATION_MARKER}`,
    };
  });
}

/** Replay the sequence recorded by the server, not a guessed category order. */
export function parseChatDisplayEvents(
  metadata: string | Record<string, unknown> | null | undefined,
  tools: ToolCall[],
  timestamp: Date,
  t: (key: string, options?: Record<string, unknown>) => string,
): StreamRenderItem[] | undefined {
  if (!metadata) return undefined;
  try {
    const parsed: unknown = typeof metadata === 'string' ? JSON.parse(metadata) : metadata;
    if (!parsed || typeof parsed !== 'object') return undefined;
    const record = parsed as { display_events?: unknown; compaction?: { summary?: unknown } };
    const events = record.display_events;
    if (!Array.isArray(events) || events.length === 0) return undefined;
    const items: StreamRenderItem[] = [];
    let thinkingBlockCursor = 0;
    for (const [index, event] of events.entries()) {
      if (!event || typeof event !== 'object') return undefined;
      const id = `history-event-${index}`;
      const base = { id, timestamp };
      if (event.type === 'content') {
        if (typeof event.content !== 'string') return undefined;
        items.push({ ...base, type: 'content', content: event.content });
        continue;
      }
      if (event.type === 'thinking_content') {
        const hasContent = (event as { has_content?: unknown }).has_content === true;
        if (typeof event.content !== 'string' && !hasContent) return undefined;
        const rawContent = typeof event.content === 'string' ? event.content : '';
        const rawCharCount = (event as { char_count?: unknown }).char_count;
        const thinkingCharCount =
          typeof rawCharCount === 'number' && Number.isFinite(rawCharCount) && rawCharCount >= 0
            ? rawCharCount
            : undefined;
        const blockIndex = thinkingBlockCursor++;
        items.push({
          ...base,
          type: 'thinking_content',
          content: rawContent,
          thinkingBlockIndex: blockIndex,
          ...(hasContent ? { hasContent: true } : {}),
          ...(thinkingCharCount !== undefined ? { thinkingCharCount } : {}),
        });
        continue;
      }
      if (event.type === 'tool_call') {
        if (!Number.isInteger(event.tool_call_index) || event.tool_call_index < 0) return undefined;
        const tool = tools[event.tool_call_index];
        if (!tool) return undefined;
        items.push({ ...base, type: 'tool_calls', toolCalls: [tool] });
        continue;
      }
      const data = event.data;
      if (!data || typeof data !== 'object') return undefined;
      switch (event.type) {
        case 'agent_selected':
          items.push({ ...base, type: 'agent_selected', agentType: data.agent_type, agentName: data.agent_name, iteration: data.iteration, maxIterations: data.max_iterations, remaining: data.remaining });
          break;
        case 'router_thinking':
        case 'router_decided':
          break;
        case 'handoff': {
          const content = formatHandoffMessage(data, t);
          if (content) items.push({ ...base, type: 'thinking_status', content });
          break;
        }
        case 'iteration_exhausted':
          items.push({
            ...base,
            type: 'iteration_exhausted',
            layer: data.layer,
            iterationsUsed: data.iterations_used,
            maxIterations: data.max_iterations,
            reason: data.reason,
            lastAgent: data.last_agent,
            limit: data.limit,
            ...parseIterationExhaustedFiles(data.unfinished_files, data.rolled_back_files, data.unsaved_files),
            ...(typeof data.saved_files === 'boolean' ? { savedFiles: data.saved_files } : {}),
            ...(typeof data.closing_reply === 'boolean' ? { closingReply: data.closing_reply } : {}),
          });
          break;
        case 'history_compacted': {
          // The summary lives once on the row's compaction record, not in the event.
          const summary = record.compaction?.summary;
          items.push({ ...base, type: 'history_compaction', compactionState: 'done', content: typeof summary === 'string' ? summary : undefined });
          break;
        }
        case 'workflow_stopped':
        case 'workflow_complete':
          items.push({ ...base, type: event.type, reason: data.reason, agentType: data.agent_type, message: data.message, question: data.question, context: data.context, details: data.details });
          break;
        default:
          // Unknown/invalid timelines must not hide the original message fields.
          return undefined;
      }
    }
    return items;
  } catch {
    return undefined;
  }
}
