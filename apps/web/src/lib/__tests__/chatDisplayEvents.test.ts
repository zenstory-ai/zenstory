import { describe, expect, it } from 'vitest';
import { dropProgressOnlyItems, parseChatDisplayEvents } from '../chatDisplayEvents';
import type { ToolCall } from '../../types';

const timestamp = new Date('2026-10-05T10:00:00Z');
const tools: ToolCall[] = [
  { id: 'one', tool_name: 'query_files', arguments: {}, status: 'success', result: { items: [] } },
  { id: 'two', tool_name: 'edit_file', arguments: {}, status: 'error', error: 'Edit rejected' },
];
const t = (key: string, options?: Record<string, unknown>) => (options?.agent ? `${key}:${options.agent}` : key);

describe('persisted chat display sequence', () => {
  it('replays the history compaction marker at its place with the summary from the compaction record', () => {
    const metadata = JSON.stringify({
      engine: 'loop',
      compaction: { summary: 'Handoff summary', covers_through_message_id: 'row-1', created_at: 'x' },
      display_events: [
        { type: 'history_compacted', data: {} },
        { type: 'content', content: 'Reply' },
      ],
    });
    const items = parseChatDisplayEvents(metadata, tools, timestamp, t)!;
    expect(items.map(item => item.type)).toEqual(['history_compaction', 'content']);
    expect(items[0]).toMatchObject({ compactionState: 'done', content: 'Handoff summary' });
    expect(items[0].transient).toBeUndefined();

    // A marker without a readable summary still replays (just not expandable).
    const bare = parseChatDisplayEvents(
      JSON.stringify({ display_events: [{ type: 'history_compacted', data: {} }] }), tools, timestamp, t,
    )!;
    expect(bare[0]).toMatchObject({ type: 'history_compaction', compactionState: 'done', content: undefined });
  });


  it('retains multiple tool cycles and controls, resolving the final tool state at its original position', () => {
    const events = [
      { type: 'content', content: 'First' },
      { type: 'tool_call', tool_call_index: 0 },
      { type: 'content', content: 'Second' },
      { type: 'handoff', data: { target_agent: 'writer', reason: 'Write' } },
      { type: 'agent_selected', data: { agent_type: 'writer', agent_name: 'Writer', iteration: 2, max_iterations: 4 } },
      { type: 'tool_call', tool_call_index: 1 },
      { type: 'content', content: 'Third' },
      { type: 'workflow_stopped', data: { reason: 'clarification_needed', question: 'Which ending?' } },
    ];
    const items = parseChatDisplayEvents(JSON.stringify({ display_events: events }), tools, timestamp, t)!;
    expect(items.map(item => item.type)).toEqual(['content', 'tool_calls', 'content', 'thinking_status', 'agent_selected', 'tool_calls', 'content', 'workflow_stopped']);
    expect(items[1].toolCalls).toEqual([tools[0]]);
    expect(items[5].toolCalls).toEqual([tools[1]]);
    expect(items[3].content).toBe('chat:workflow.handoffMessage:chat:workflow.agents.writer');
    expect(items[4].iteration).toBe(2);
    expect(items[7].question).toBe('Which ending?');
    expect(new Set(items.map(item => item.id)).size).toBe(events.length);
  });

  it('replays a single-agent loop row (no routing, no handoffs) in full without falling back', () => {
    const events = [
      { type: 'thinking_content', content: 'Reasoning' },
      { type: 'content', content: 'First' },
      { type: 'tool_call', tool_call_index: 0 },
      { type: 'thinking_content', content: 'More reasoning' },
      { type: 'tool_call', tool_call_index: 1 },
      { type: 'content', content: 'Second' },
      { type: 'iteration_exhausted', data: { layer: 'tool_call', iterations_used: 8, max_iterations: 8, reason: 'internal',
        last_agent: null, limit: 'wall_clock' } },
    ];
    const metadata = JSON.stringify({ routing: null, display_events: events });
    const items = parseChatDisplayEvents(metadata, tools, timestamp, t);
    expect(items).toBeDefined();
    expect(items!.map(item => item.type)).toEqual(['thinking_content', 'content', 'tool_calls', 'thinking_content', 'tool_calls', 'content', 'iteration_exhausted']);
    expect(items![2].toolCalls).toEqual([tools[0]]);
    expect(items![4].toolCalls).toEqual([tools[1]]);
    expect(items![6]).toMatchObject({ layer: 'tool_call', iterationsUsed: 8, maxIterations: 8, lastAgent: null, limit: 'wall_clock' });
  });

  it('shows handoffs with the role name and drops handoffs to unknown internal ids', () => {
    const events = [
      { type: 'handoff', data: { target_agent: 'quality_reviewer', reason: '' } },
      { type: 'handoff', data: { target_agent: 'mystery_agent', reason: 'Hidden' } },
    ];
    const items = parseChatDisplayEvents(JSON.stringify({ display_events: events }), tools, timestamp, t)!;
    expect(items).toHaveLength(1);
    expect(items[0].content).toBe('chat:workflow.handoffMessageShort:chat:workflow.agents.quality_reviewer');
    expect(items[0].content).not.toContain('mystery_agent');
  });

  it('keeps the unfinished and removed files of an empty-file stop after a reload', () => {
    const events = [{ type: 'iteration_exhausted', data: { layer: 'empty_file_correction', iterations_used: 2, max_iterations: 2, reason: 'internal',
      unfinished_files: [{ id: 'kept', title: '第一章' }], rolled_back_files: [{ id: 'gone', title: '第二章' }] } }];
    const items = parseChatDisplayEvents(JSON.stringify({ display_events: events }), [], timestamp, t)!;
    expect(items[0]).toMatchObject({ type: 'iteration_exhausted', layer: 'empty_file_correction', unfinishedFiles: ['第一章'], rolledBackFiles: ['第二章'] });
  });

  it('keeps the chapters whose rewrite was not saved after a reload', () => {
    const events = [{ type: 'iteration_exhausted', data: { layer: 'chapter_replacement_unsaved', iterations_used: 2, max_iterations: 12,
      reason: 'internal', unsaved_files: [{ id: 'kept', title: '第三章' }] } }];
    const items = parseChatDisplayEvents(JSON.stringify({ display_events: events }), [], timestamp, t)!;
    expect(items[0]).toMatchObject({ type: 'iteration_exhausted', layer: 'chapter_replacement_unsaved', unsavedFiles: ['第三章'] });
  });

  it.each([[true, { closingReply: true }], [false, { closingReply: false }], [undefined, {}]])(
    'keeps whether a closing reply was delivered after a reload (%s)', (closing_reply, expected) => {
      const events = [{ type: 'iteration_exhausted', data: { layer: 'tool_call', limit: 'wall_clock', saved_files: true, closing_reply } }];
      const [item] = parseChatDisplayEvents(JSON.stringify({ display_events: events }), [], timestamp, t)!;
      expect('closingReply' in item).toBe('closingReply' in expected);
      expect(item).toMatchObject({ savedFiles: true, ...expected });
    });

  it('replays the time pause the server appends after the reply (graph wrap-up or hard timeout after writes)', () => {
    const events = [
      { type: 'content', content: '第3章写好了。' },
      { type: 'iteration_exhausted', data: { layer: 'collaboration', iterations_used: 2, max_iterations: 12, reason: 'internal',
        last_agent: 'writer', limit: 'wall_clock' } },
    ];
    const items = parseChatDisplayEvents(JSON.stringify({ display_events: events }), [], timestamp, t)!;
    expect(items.map(item => item.type)).toEqual(['content', 'iteration_exhausted']);
    expect(items[1]).toMatchObject({ layer: 'collaboration', limit: 'wall_clock', lastAgent: 'writer' });
  });

  it('maps reasoning, exhaustion and completion while ignoring legacy router events', () => {
    const events = [
      { type: 'thinking_content', content: 'Reasoning' },
      { type: 'router_thinking', data: { message: 'Choosing an agent' } },
      { type: 'router_decided', data: { initial_agent: 'planner', workflow_plan: 'Plan then write', workflow_agents: ['planner', 'writer'], routing_metadata: { decision: 'explicit' } } },
      { type: 'iteration_exhausted', data: { layer: 'tool_call', iterations_used: 4, max_iterations: 4, reason: 'Limit', last_agent: 'writer' } },
      { type: 'workflow_complete', data: { reason: 'complete', agent_type: 'writer', message: 'Done', confidence: 1 } },
    ];
    const items = parseChatDisplayEvents(JSON.stringify({ display_events: events }), [], timestamp, t)!;
    expect(items.map(item => item.type)).toEqual(['thinking_content', 'iteration_exhausted', 'workflow_complete']);
    expect(items[0].content).toBe('Reasoning');
    expect(items[1]).toMatchObject({ layer: 'tool_call', iterationsUsed: 4, maxIterations: 4, lastAgent: 'writer' });
    expect(items[2]).toMatchObject({ reason: 'complete', agentType: 'writer', message: 'Done' });
  });

  it('history replay skips legacy router events without invalidating the timeline and keeps handoff lines', () => {
    const events = [
      { type: 'router_thinking', data: { message: '高质量模式：正在规划工作流...' } },
      { type: 'router_decided', data: { initial_agent: 'planner', workflow_plan: '', workflow_agents: ['writer'] } },
      { type: 'handoff', data: { target_agent: 'writer', reason: 'Write' } },
      { type: 'content', content: '写好了' },
    ];
    const items = parseChatDisplayEvents(JSON.stringify({ display_events: events }), [], timestamp, t)!;
    expect(items.map(item => item.type)).toEqual(['thinking_status', 'content']);
    expect(items.some(item => item.content?.includes('正在规划工作流'))).toBe(false);
  });

  it('drops progress-only lines from a finished round while keeping handoffs and text', () => {
    const now = new Date();
    const items = [
      { id: 'a', type: 'thinking_status' as const, content: '正在组装上下文...', transient: true, timestamp: now },
      { id: 'b', type: 'thinking_status' as const, content: '正在思考...', transient: true, timestamp: now },
      { id: 'c', type: 'thinking_status' as const, content: '接下来由内容创作者继续', timestamp: now },
      { id: 'd', type: 'content' as const, content: '正文', timestamp: now },
    ];
    expect(dropProgressOnlyItems(items).map(item => item.id)).toEqual(['c', 'd']);
  });

  it('accepts pre-parsed metadata objects identically to JSON strings', () => {
    const metadataObj = {
      display_events: [
        { type: 'history_compacted', data: {} },
        { type: 'content', content: '继续写下一章。' },
      ],
      compaction: { summary: '前文摘要' },
    };
    const fromObject = parseChatDisplayEvents(metadataObj, tools, timestamp, t);
    const fromString = parseChatDisplayEvents(JSON.stringify(metadataObj), tools, timestamp, t);
    expect(fromObject).toEqual(fromString);
    expect(parseChatDisplayEvents({}, tools, timestamp, t)).toBeUndefined();
  });

  it.each([
    null, '{', '{}', 'null', '{"display_events":[null]}', '{"display_events":[{"type":"agent_selected"}]}', '{"display_events":[]}',
    JSON.stringify({ display_events: [{ type: 'tool_call', tool_call_index: 9 }] }),
    JSON.stringify({ display_events: [{ type: 'tool_call', tool_call_index: -1 }] }),
    JSON.stringify({ display_events: [{ type: 'content', content: null }] }),
    JSON.stringify({ display_events: [{ type: 'future-event', data: {} }] }),
  ])('retains legacy rendering when original sequence is absent or invalid: %s', metadata => {
    expect(parseChatDisplayEvents(metadata, tools, timestamp, t)).toBeUndefined();
  });
});
