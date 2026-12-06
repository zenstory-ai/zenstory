import React from 'react';
import { act, fireEvent, render, renderHook, screen, waitFor } from '@testing-library/react';
import { QueryClient } from '@tanstack/react-query';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import type { TFunction } from 'i18next';
import { useChatHistory } from '../useChatHistory';
import type { Message } from '../../MessageList';
import { MessageList } from '../../MessageList';
import { ThinkingContent } from '../../ThinkingContent';
import {
  PERSISTED_THINKING_MAX_CHARS,
  parseChatDisplayEvents,
  trimFinishedThinkingItems,
} from '../../../lib/chatDisplayEvents';
import { clearThinkingBlockCache } from '../../../lib/thinkingBlockCache';
import * as chatApi from '../../../lib/chatApi';
import { MobileLayoutProvider } from '../../../contexts/MobileLayoutContext';

vi.mock('react-i18next', () => ({
  useTranslation: () => ({
    t: (key: string, defaultOrOpts?: string | { defaultValue?: string }) =>
      typeof defaultOrOpts === 'string'
        ? defaultOrOpts
        : defaultOrOpts?.defaultValue ?? key,
    i18n: { language: 'zh', resolvedLanguage: 'zh' },
  }),
  initReactI18next: { type: '3rdParty', init: () => {} },
}));

vi.mock('../../LazyMarkdown', () => ({
  LazyMarkdown: ({ children }: { children: string }) => <div data-testid="lazy-md">{children}</div>,
}));

const t = ((key: string) => key) as unknown as TFunction;

function makeBackendMsg(id: string, role: 'user' | 'assistant', content: string, createdAt: string): chatApi.ChatMessage {
  return {
    id,
    session_id: 'sess-1',
    role,
    content,
    created_at: createdAt,
  };
}

describe('Wave 2 Chat cursor pagination, lazy thinking, trimming & content-visibility', () => {
  beforeEach(() => {
    clearThinkingBlockCache();
    localStorage.clear();
  });

  afterEach(() => {
    clearThinkingBlockCache();
    vi.restoreAllMocks();
  });

  it('loadEarlierMessages passes before_id cursor and prepends older messages even on tied timestamps', async () => {
    const getRecentSpy = vi
      .spyOn(chatApi, 'getRecentMessages')
      .mockResolvedValueOnce([
        makeBackendMsg('msg-51', 'user', 'Turn 51', '2026-12-05T00:05:00Z'),
        makeBackendMsg('msg-52', 'assistant', 'Reply 52', '2026-12-05T00:05:01Z'),
      ])
      .mockResolvedValueOnce([
        // Tied timestamp with msg-51 proves cursorPrepend does not drop equal-ms rows
        makeBackendMsg('msg-49', 'user', 'Turn 49', '2026-12-05T00:04:59Z'),
        makeBackendMsg('msg-50', 'assistant', 'Reply 50', '2026-12-05T00:05:00Z'),
      ]);

    const qc = new QueryClient();
    const projectRef = { current: 'proj-1' as string | null };
    const sessionRef = { current: null as string | null };
    const messagesRef = { current: [] as Message[] };
    const setMessages: React.Dispatch<React.SetStateAction<Message[]>> = (updater) => {
      messagesRef.current = typeof updater === 'function' ? updater(messagesRef.current) : updater;
    };

    const { result } = renderHook(() =>
      useChatHistory({
        currentProjectIdRef: projectRef,
        userId: 'u1',
        queryClient: qc,
        t,
        setMessages,
        messagesRef,
        currentAgentSessionIdRef: sessionRef,
        setSuggestionDisplayState: vi.fn(),
        onResetScrollForError: vi.fn(),
      }),
    );

    await act(async () => {
      await result.current.loadChatHistory('proj-1');
    });
    expect(messagesRef.current.map((m) => m.backendMessageId)).toEqual(['msg-51', 'msg-52']);

    await act(async () => {
      await result.current.loadEarlierMessages({
        isHistoryLoadBlockedRef: { current: false },
        sendLockRef: { current: false },
        newChatAfterStopRef: { current: false },
        messagesScrollContainerRef: { current: null },
        shouldAutoScrollRef: { current: true },
      });
    });

    expect(getRecentSpy).toHaveBeenNthCalledWith(2, 'proj-1', 51, { beforeId: 'msg-51' });
    expect(messagesRef.current.map((m) => m.backendMessageId)).toEqual([
      'msg-49',
      'msg-50',
      'msg-51',
      'msg-52',
    ]);
  });

  it('reconcileAfterDisconnect passes after_id when baseline exists and preserves prior history', async () => {
    const getRecentSpy = vi
      .spyOn(chatApi, 'getRecentMessages')
      .mockResolvedValueOnce([
        makeBackendMsg('msg-1', 'user', 'Old Q', '2026-12-05T00:01:00Z'),
        makeBackendMsg('msg-2', 'assistant', 'Old A', '2026-12-05T00:01:05Z'),
      ])
      .mockResolvedValueOnce([
        makeBackendMsg('msg-3', 'user', 'New Q', '2026-12-05T00:02:00Z'),
        makeBackendMsg('msg-4', 'assistant', 'Recovered A', '2026-12-05T00:02:10Z'),
      ]);

    const qc = new QueryClient();
    const projectRef = { current: 'proj-1' as string | null };
    const sessionRef = { current: 'sess-1' as string | null };
    const messagesRef = { current: [] as Message[] };
    const setMessages: React.Dispatch<React.SetStateAction<Message[]>> = (updater) => {
      messagesRef.current = typeof updater === 'function' ? updater(messagesRef.current) : updater;
    };

    const { result } = renderHook(() =>
      useChatHistory({
        currentProjectIdRef: projectRef,
        userId: 'u1',
        queryClient: qc,
        t,
        setMessages,
        messagesRef,
        currentAgentSessionIdRef: sessionRef,
        setSuggestionDisplayState: vi.fn(),
        onResetScrollForError: vi.fn(),
      }),
    );

    await act(async () => {
      await result.current.loadChatHistory('proj-1');
    });

    // Simulate optimistic local user message appended before SSE dropped
    messagesRef.current = [
      ...messagesRef.current,
      { id: 'local-user-3', role: 'user', content: 'New Q', timestamp: new Date('2026-12-05T00:02:00Z') },
    ];

    let reconciled = false;
    await act(async () => {
      reconciled = await result.current.reconcileAfterDisconnect(
        'proj-1',
        new Set(['msg-1', 'msg-2']),
        'sess-1',
        () => true,
        'msg-2',
      );
    });

    expect(reconciled).toBe(true);
    expect(getRecentSpy).toHaveBeenNthCalledWith(2, 'proj-1', 50, { afterId: 'msg-2' });
    expect(messagesRef.current.map((m) => m.backendMessageId)).toEqual([
      'msg-1',
      'msg-2',
      'msg-3',
      'msg-4',
    ]);
  });

  it('ThinkingContent renders collapsed toggle for omitted historical thinking, lazily fetches on expand, caches, and recovers from errors', async () => {
    // Even if user previously expanded thinking globally, lazy historical rows must NOT fetch eagerly on mount
    localStorage.setItem('zenstory_thinking_expanded_v2', 'true');

    const getThinkingSpy = vi
      .spyOn(chatApi.chatApi, 'getMessageThinking')
      .mockRejectedValueOnce(new Error('temporary glitch'))
      .mockResolvedValueOnce({
        message_id: 'msg-hist-1',
        thinking_blocks: [
          { index: 0, content: 'First historical reasoning block' },
          { index: 1, content: 'Second historical reasoning block' },
        ],
      });

    render(
      <ThinkingContent
        content=""
        hasContent={true}
        thinkingCharCount={420}
        messageId="msg-hist-1"
        blockIndex={1}
      />,
    );

    const toggle = screen.getByRole('button', { name: '展开思考过程' });
    expect(toggle).toHaveAttribute('aria-expanded', 'false');
    expect(getThinkingSpy).not.toHaveBeenCalled();

    // First click fails -> shows error & retry button
    fireEvent.click(toggle);
    await waitFor(() => expect(screen.getByTestId('thinking-lazy-error')).toBeInTheDocument());
    expect(getThinkingSpy).toHaveBeenCalledTimes(1);

    // Retry succeeds -> displays matching blockIndex=1 content
    fireEvent.click(screen.getByRole('button', { name: 'common:retry' }));
    await waitFor(() =>
      expect(screen.getByTestId('lazy-md')).toHaveTextContent('Second historical reasoning block'),
    );
    expect(getThinkingSpy).toHaveBeenCalledTimes(2);

    // Collapse & re-expand -> served from cache without a 3rd network call
    fireEvent.click(screen.getByRole('button', { name: '收起思考过程' }));
    fireEvent.click(screen.getByRole('button', { name: '展开思考过程' }));
    expect(getThinkingSpy).toHaveBeenCalledTimes(2);
    expect(screen.getByTestId('lazy-md')).toHaveTextContent('Second historical reasoning block');
  });

  it('parseChatDisplayEvents preserves has_content/char_count and trimFinishedThinkingItems caps RAM at 8000 chars', () => {
    const ts = new Date('2026-12-05T00:00:00Z');
    const parsed = parseChatDisplayEvents(
      {
        display_events: [
          { type: 'thinking_content', content: '', has_content: true, char_count: 15234 },
          { type: 'content', content: 'Final answer' },
        ],
      },
      [],
      ts,
      (k) => k,
    );
    expect(parsed).toHaveLength(2);
    expect(parsed![0]).toMatchObject({
      type: 'thinking_content',
      content: '',
      hasContent: true,
      thinkingCharCount: 15234,
      thinkingBlockIndex: 0,
    });

    const hugeThinking = '思'.repeat(20_000);
    const trimmed = trimFinishedThinkingItems([
      { id: 't1', type: 'thinking_content', content: hugeThinking, timestamp: ts },
      { id: 'c1', type: 'content', content: 'Keep full reply', timestamp: ts },
    ]);
    expect(trimmed[0].content!.length).toBe(PERSISTED_THINKING_MAX_CHARS);
    expect(trimmed[0].content!.endsWith('\n…')).toBe(true);
    expect(trimmed[0].thinkingCharCount).toBe(20_000);
    expect(trimmed[1].content).toBe('Keep full reply');
  });

  it('MessageList applies cv-auto-chat-row to settled historical rows but NOT to the active streaming tail', () => {
    const ts = new Date('2026-12-05T00:00:00Z');
    const { container } = render(
      <MobileLayoutProvider>
        <MessageList
          messages={[
            { id: 'm1', role: 'user', content: 'Hello', timestamp: ts },
            { id: 'm2', role: 'assistant', content: 'World', timestamp: ts },
          ]}
          streamRenderItems={[
            { id: 's1', type: 'content', content: 'Streaming now...', timestamp: ts },
          ]}
        />
      </MobileLayoutProvider>,
    );

    const settledRows = container.querySelectorAll('.cv-auto-chat-row');
    expect(settledRows).toHaveLength(2);
    // Streaming tail must NOT have cv-auto-chat-row
    const streamingTextNode = screen.getByText('Streaming now...');
    expect(streamingTextNode.closest('.cv-auto-chat-row')).toBeNull();
  });
});
