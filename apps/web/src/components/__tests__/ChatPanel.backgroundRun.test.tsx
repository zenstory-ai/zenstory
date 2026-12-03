import { act, render, screen, waitFor } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { useSyncExternalStore } from 'react';
import { SSE_DISCONNECT_RECONCILE_DELAY_MS } from '../../lib/agentApi';
import {
  readPendingAgentRun,
  writePendingAgentRun,
  PENDING_AGENT_RUN_MAX_AGE_MS,
} from '../../lib/pendingAgentRun';

// A round that lost its connection but is still running on the server: what the chat panel
// shows while it is followed, and how it settles once the server reports the run over.
// The stream hook is replaced by a controllable stand-in; its own behaviour is covered in
// hooks/__tests__/useAgentStream.test.ts.

type StreamSnapshot = {
  isStreaming: boolean;
  isThinking: boolean;
  error: string | null;
  errorCode: string | null;
  retryable: boolean;
  backgroundRun: 'checking' | 'running' | null;
  isStopping?: boolean;
};

const IDLE_STREAM: StreamSnapshot = {
  isStreaming: false,
  isThinking: false,
  error: null,
  errorCode: null,
  retryable: false,
  backgroundRun: null,
};

// ChatPanel is wrapped in React.memo with no props; context and hook state reach it through
// subscribable stores so a change always re-renders it.
const stores = vi.hoisted(() => {
  const listeners = new Set<() => void>();
  const notify = () => listeners.forEach((listener) => listener());
  const store = {
    projectId: 'proj-1',
    stream: null as unknown,
    subscribe(listener: () => void) {
      listeners.add(listener);
      return () => {
        listeners.delete(listener);
      };
    },
    setProjectId(id: string) {
      store.projectId = id;
      notify();
    },
    setStream(next: unknown) {
      store.stream = next;
      notify();
    },
  };
  return store;
});

const mocks = vi.hoisted(() => ({
  getRecentMessages: vi.fn(),
  createNewSession: vi.fn(),
  fetchAgentRunStatus: vi.fn(),
  trackBackgroundRunConcluded: vi.fn(),
  startStream: vi.fn(),
  stop: vi.fn(),
  reset: vi.fn(),
  clearError: vi.fn(),
  attachBackgroundRun: vi.fn(),
  triggerFileTreeRefresh: vi.fn(),
  triggerEditorRefresh: vi.fn(),
  selectedItem: null as { id: string; type: string } | null,
  streamOptions: null as Record<string, (...args: unknown[]) => unknown> | null,
}));

vi.mock('react-i18next', () => ({
  initReactI18next: { type: '3rdParty', init: () => {} },
  useTranslation: () => ({
    t: (key: string) => key,
    i18n: { language: 'en' },
  }),
}));

vi.mock('../subscription/QuotaBadge', () => ({
  QuotaBadge: () => <div data-testid="quota-badge" />,
}));

vi.mock('../../contexts/ProjectContext', () => ({
  useProject: () => {
    const currentProjectId = useSyncExternalStore(
      (listener) => stores.subscribe(listener),
      () => stores.projectId,
    );
    return {
      currentProjectId,
      currentProject: { id: currentProjectId, project_type: 'novel' },
      selectedItem: mocks.selectedItem,
      fileTreeVersion: 1,
      triggerFileTreeRefresh: mocks.triggerFileTreeRefresh,
      triggerEditorRefresh: mocks.triggerEditorRefresh,
      setAiEditingFileId: vi.fn(),
      setIsChatStreaming: vi.fn(),
      pendingAgentUiAction: null,
      consumeAgentUiAction: vi.fn(),
      setSelectedItem: vi.fn(),
      appendFileContent: vi.fn(),
      finishFileStreaming: vi.fn(),
      startFileStreaming: vi.fn(),
      streamingFileId: null,
      refreshProject: vi.fn(),
    };
  },
}));

vi.mock('../../contexts/AuthContext', () => ({
  useAuth: () => ({ user: { id: 'user-1' } }),
}));

vi.mock('../../contexts/MobileLayoutContext', () => ({
  useMobileLayout: () => ({
    isMobile: false,
    activePanel: 'chat',
    chatFocusRequest: 0,
    switchToEditor: vi.fn(),
    focusChatInput: vi.fn(),
  }),
}));

vi.mock('../../contexts/MaterialAttachmentContext', () => ({
  useMaterialAttachment: () => ({
    attachedFileIds: [],
    attachedLibraryMaterials: [],
    clearMaterials: vi.fn(),
  }),
}));

vi.mock('../../contexts/TextQuoteContext', () => ({
  useTextQuote: () => ({ quotes: [], clearQuotes: vi.fn() }),
}));

vi.mock('../../hooks/useFirstWork', () => ({
  useFirstWork: () => ({ data: null, isSuccess: true }),
  needsStaticFirstWorkGuidance: () => false,
}));

vi.mock('../../hooks/useLeaveWhileGenerating', () => ({
  useLeaveWhileGenerating: () => ({ leavePending: false, roundEnded: false, confirmLeave: vi.fn(), cancelLeave: vi.fn() }),
}));

vi.mock('../../hooks/useQuotaRefreshAfterLeave', () => ({
  useQuotaRefreshAfterLeave: vi.fn(),
}));

vi.mock('../../hooks/useDraftPersistence', () => ({
  appendDraftForProject: vi.fn(() => true),
  useDraftPersistence: () => ({ draft: '', saveDraft: vi.fn(), clearDraft: vi.fn() }),
}));

vi.mock('../../lib/api', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../../lib/api')>();
  return {
    ...actual,
    projectApi: {
      ...actual.projectApi,
      getProgress: vi.fn().mockResolvedValue([]),
    },
  };
});

vi.mock('../../lib/chatApi', () => ({
  getRecentMessages: (...args: unknown[]) => mocks.getRecentMessages(...args),
  createNewSession: (...args: unknown[]) => mocks.createNewSession(...args),
  submitMessageFeedback: vi.fn(),
}));

vi.mock('../../lib/agentApi', async () => {
  const actual = await vi.importActual<typeof import('../../lib/agentApi')>('../../lib/agentApi');
  return {
    ...actual,
    fetchSuggestions: vi.fn().mockResolvedValue([]),
    fetchAgentRunStatus: (...args: unknown[]) => mocks.fetchAgentRunStatus(...args),
  };
});

vi.mock('../../lib/agentStreamTelemetry', async () => {
  const actual = await vi.importActual<typeof import('../../lib/agentStreamTelemetry')>(
    '../../lib/agentStreamTelemetry',
  );
  return {
    ...actual,
    trackBackgroundRunConcluded: (...args: unknown[]) => mocks.trackBackgroundRunConcluded(...args),
  };
});

vi.mock('../../lib/subscriptionApi', () => ({
  subscriptionApi: {
    getQuota: vi.fn().mockResolvedValue({
      ai_conversations: { used: 1, limit: 3, reset_at: '2026-11-28T16:00:00Z' },
    }),
  },
  subscriptionQueryKeys: {
    quota: () => ['quota'],
    status: () => ['status', 'user-1'],
  },
}));

vi.mock('../../hooks/useAgentStream', () => ({
  useAgentStream: (_projectId: string, options: Record<string, (...args: unknown[]) => unknown>) => {
    mocks.streamOptions = options;
    const stream = useSyncExternalStore(
      (listener) => stores.subscribe(listener),
      () => stores.stream as StreamSnapshot,
    );
    return {
      state: { ...stream, content: '' },
      startStream: mocks.startStream,
      stop: mocks.stop,
      isStopping: stream.isStopping === true,
      reset: mocks.reset,
      whenStreamClosed: vi.fn().mockResolvedValue(undefined),
      isStreaming: stream.isStreaming,
      isThinking: stream.isThinking,
      error: stream.error,
      errorCode: stream.errorCode,
      clearError: mocks.clearError,
      retryable: stream.retryable,
      backgroundRun: stream.backgroundRun,
      attachBackgroundRun: mocks.attachBackgroundRun,
      sessionId: 'sess-1',
      sendSteeringMessage: vi.fn(),
    };
  },
}));

vi.mock('../MessageList', () => ({
  MessageList: ({ messages }: { messages: Array<{ id: string; role: string; content: string }> }) => (
    <div data-testid="mock-message-list">
      {messages.map((m) => (
        <div key={m.id} data-role={m.role}>
          {m.content}
        </div>
      ))}
    </div>
  ),
}));

vi.mock('../MessageInput', () => ({
  MessageInput: ({ onSend }: { onSend: (msg: string) => void }) => (
    <button type="button" data-testid="mock-send" onClick={() => onSend('Write chapter 1')}>
      Send
    </button>
  ),
}));

vi.mock('../subscription/ChatQuotaCard', () => ({
  ChatQuotaCard: () => null,
}));

vi.mock('../subscription/UpgradePromptModal', () => ({
  UpgradePromptModal: () => null,
}));

import { ChatPanel } from '../ChatPanel';

const RUN_TOKEN = '0f8fad5b-d9cb-469f-a165-70867728950e';
const DROP_MESSAGE = 'Connection lost. Please try again.';
const IDLE = { state: 'idle', run: null };

const runningIn = (projectId: string, token = RUN_TOKEN) => ({
  state: 'running',
  run: {
    agent_run_id: 'run-7',
    project_id: projectId,
    session_id: 'sess-7',
    client_run_token: token,
    detached: true,
    stop_requested: false,
    elapsed_ms: 20_000,
  },
});

const persistedRound = [
  {
    id: 'u-1',
    session_id: 'sess-1',
    role: 'user',
    content: 'Write chapter 1',
    created_at: '2026-11-28T10:00:00Z',
  },
  {
    id: 'a-1',
    session_id: 'sess-1',
    role: 'assistant',
    content: 'Chapter 1 has been drafted and saved.',
    created_at: '2026-11-28T10:01:00Z',
  },
];

const concluded = (overrides: Record<string, unknown> = {}) => ({
  outcome: 'idle',
  durationMs: 42_000,
  wasRunning: true,
  stopRequested: false,
  attached: false,
  ...overrides,
});

function renderChatPanel() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <ChatPanel />
    </QueryClientProvider>,
  );
}

const setStream = (patch: Partial<StreamSnapshot>) =>
  act(() => {
    stores.setStream({ ...IDLE_STREAM, ...patch });
  });

/** Mount, send one message, and wait for the mount-time history load and run check. */
async function sendOneMessage() {
  const view = renderChatPanel();
  await waitFor(() => expect(mocks.fetchAgentRunStatus).toHaveBeenCalledTimes(1));
  act(() => {
    screen.getByTestId('mock-send').click();
  });
  expect(mocks.startStream).toHaveBeenCalledTimes(1);
  return view;
}

/** The hook reports the followed run over: first the conclusion, then the error itself. */
function concludeBackgroundRun(conclusion: Record<string, unknown>) {
  act(() => {
    mocks.streamOptions?.onBackgroundRunConcluded?.(conclusion);
    mocks.streamOptions?.onError?.(DROP_MESSAGE, 'STREAM_ERROR', true);
    stores.setStream({ ...IDLE_STREAM, error: DROP_MESSAGE, errorCode: 'STREAM_ERROR', retryable: true });
  });
}

const advance = (ms: number) =>
  act(async () => {
    await vi.advanceTimersByTimeAsync(ms);
  });

describe('ChatPanel while a round runs on without its connection', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    stores.projectId = 'proj-1';
    stores.stream = { ...IDLE_STREAM };
    mocks.selectedItem = null;
    mocks.getRecentMessages.mockReset();
    mocks.getRecentMessages.mockResolvedValue([]);
    mocks.createNewSession.mockResolvedValue({ id: 'sess-new', title: 'New Chat' });
    mocks.fetchAgentRunStatus.mockReset();
    mocks.fetchAgentRunStatus.mockResolvedValue(IDLE);
    mocks.startStream.mockReset();
    mocks.startStream.mockReturnValue(RUN_TOKEN);
  });

  afterEach(() => {
    vi.useRealTimers();
  });

  describe('status line', () => {
    it('replaces the live activity line while the state is being checked, and says so once the run is confirmed', async () => {
      await sendOneMessage();

      act(() => {
        mocks.streamOptions?.onStart?.();
      });
      await setStream({ isStreaming: true });
      expect(screen.getByTestId('stream-activity-line')).toBeInTheDocument();
      expect(screen.queryByTestId('background-run-notice')).toBeNull();

      await setStream({ isStreaming: true, backgroundRun: 'checking' });
      expect(screen.getByTestId('background-run-notice')).toHaveAttribute('data-state', 'checking');
      expect(screen.getByTestId('background-run-notice')).toHaveTextContent('chat:backgroundRun.checking');
      // The activity line would pretend text is still arriving.
      expect(screen.queryByTestId('stream-activity-line')).toBeNull();
      expect(screen.queryByRole('alert')).toBeNull();

      await setStream({ isStreaming: true, backgroundRun: 'running' });
      expect(screen.getByTestId('background-run-notice')).toHaveAttribute('data-state', 'running');
      expect(screen.getByTestId('background-run-notice')).toHaveTextContent('chat:backgroundRun.running');
      expect(screen.queryByRole('alert')).toBeNull();
      expect(screen.queryByRole('button', { name: 'common:retry' })).toBeNull();
    });

    it('says the round is being stopped once the author asked for that', async () => {
      await sendOneMessage();

      await setStream({ isStreaming: true, backgroundRun: 'running', isStopping: true });

      // "Still working" would contradict the stop the author just asked for.
      expect(screen.getByTestId('background-run-notice')).toHaveAttribute('data-state', 'stopping');
      expect(screen.getByTestId('background-run-notice')).toHaveTextContent('chat:backgroundRun.stopping');
    });
  });

  describe('when the server reports the run over', () => {
    it('looks for the result at once, keeps the error card and Retry hidden meanwhile, and shows the result when it is there', async () => {
      mocks.selectedItem = { id: 'file-open', type: 'draft' };
      await sendOneMessage();
      await setStream({ isStreaming: true, backgroundRun: 'running' });
      // The history rows land a moment after the run leaves the registry.
      mocks.getRecentMessages.mockResolvedValueOnce([]).mockResolvedValueOnce(persistedRound);
      const historyReadsBefore = mocks.getRecentMessages.mock.calls.length;
      vi.useFakeTimers();

      concludeBackgroundRun(concluded());
      await advance(0);

      // Read right away, not after the 1.5 s grace of a plain disconnect.
      expect(mocks.getRecentMessages).toHaveBeenCalledTimes(historyReadsBefore + 1);
      // Not there yet: still no error card, no Retry, no "unanswered" note.
      expect(screen.getByTestId('background-run-notice')).toHaveAttribute('data-state', 'finishing');
      expect(screen.queryByRole('alert')).toBeNull();
      expect(screen.queryByRole('button', { name: 'common:retry' })).toBeNull();
      expect(screen.queryByTestId('chat-unanswered-note')).toBeNull();
      expect(mocks.clearError).not.toHaveBeenCalled();

      await advance(SSE_DISCONNECT_RECONCILE_DELAY_MS);

      expect(mocks.getRecentMessages).toHaveBeenCalledTimes(historyReadsBefore + 2);
      expect(screen.getByTestId('mock-message-list')).toHaveTextContent('Chapter 1 has been drafted and saved.');
      expect(screen.queryByTestId('background-run-notice')).toBeNull();
      expect(mocks.clearError).toHaveBeenCalledTimes(1);
      // What the run wrote after the drop: the file tree and the open file are refreshed.
      expect(mocks.triggerFileTreeRefresh).toHaveBeenCalledTimes(1);
      expect(mocks.triggerEditorRefresh).toHaveBeenCalledTimes(1);
      expect(mocks.triggerEditorRefresh).toHaveBeenCalledWith('file-open');
      // Read-only recovery: the generation request was sent once, by the author.
      expect(mocks.startStream).toHaveBeenCalledTimes(1);
      expect(mocks.trackBackgroundRunConcluded).toHaveBeenCalledTimes(1);
      expect(mocks.trackBackgroundRunConcluded).toHaveBeenCalledWith({
        projectId: 'proj-1',
        outcome: 'idle',
        durationMs: 42_000,
        wasRunning: true,
        stopRequested: false,
        attached: false,
        reconciled: true,
      });
    });

    it('does not refresh the editor when no file is open', async () => {
      mocks.selectedItem = { id: 'folder-1', type: 'folder' };
      await sendOneMessage();
      await setStream({ isStreaming: true, backgroundRun: 'running' });
      mocks.getRecentMessages.mockResolvedValue(persistedRound);
      vi.useFakeTimers();

      concludeBackgroundRun(concluded());
      await advance(0);

      expect(mocks.clearError).toHaveBeenCalledTimes(1);
      expect(mocks.triggerFileTreeRefresh).toHaveBeenCalledTimes(1);
      expect(mocks.triggerEditorRefresh).not.toHaveBeenCalled();
    });

    it('falls back to the error card with Retry only after three more looks found nothing', async () => {
      await sendOneMessage();
      await setStream({ isStreaming: true, backgroundRun: 'running' });
      const historyReadsBefore = mocks.getRecentMessages.mock.calls.length;
      vi.useFakeTimers();

      concludeBackgroundRun(concluded());
      await advance(0);
      await advance(SSE_DISCONNECT_RECONCILE_DELAY_MS);
      await advance(SSE_DISCONNECT_RECONCILE_DELAY_MS);
      expect(mocks.getRecentMessages).toHaveBeenCalledTimes(historyReadsBefore + 3);
      expect(screen.queryByRole('alert')).toBeNull();
      expect(screen.getByTestId('background-run-notice')).toBeInTheDocument();

      await advance(SSE_DISCONNECT_RECONCILE_DELAY_MS);

      expect(mocks.getRecentMessages).toHaveBeenCalledTimes(historyReadsBefore + 4);
      expect(screen.queryByTestId('background-run-notice')).toBeNull();
      expect(screen.getByRole('alert')).toHaveTextContent(DROP_MESSAGE);
      // Retrying stays the author's decision.
      expect(screen.getByRole('button', { name: 'common:retry' })).toBeInTheDocument();
      expect(mocks.clearError).not.toHaveBeenCalled();
      expect(mocks.triggerEditorRefresh).not.toHaveBeenCalled();
      expect(mocks.startStream).toHaveBeenCalledTimes(1);
      expect(mocks.trackBackgroundRunConcluded).toHaveBeenCalledWith(
        expect.objectContaining({ outcome: 'idle', reconciled: false }),
      );
      // Settled: no further reads.
      await advance(SSE_DISCONNECT_RECONCILE_DELAY_MS * 4);
      expect(mocks.getRecentMessages).toHaveBeenCalledTimes(historyReadsBefore + 4);
    });

    it.each([
      ['the author stopped the run', { stopRequested: true }],
      ['this tab only watched the run', { attached: true }],
    ])('shows no error when nothing was found and %s', async (_label, overrides) => {
      mocks.selectedItem = { id: 'file-open', type: 'draft' };
      await sendOneMessage();
      await setStream({ isStreaming: true, backgroundRun: 'running' });
      vi.useFakeTimers();

      concludeBackgroundRun(concluded(overrides));
      await advance(SSE_DISCONNECT_RECONCILE_DELAY_MS * 4);

      expect(screen.queryByTestId('background-run-notice')).toBeNull();
      expect(mocks.clearError).toHaveBeenCalledTimes(1);
      expect(mocks.trackBackgroundRunConcluded).toHaveBeenCalledWith(
        expect.objectContaining({ reconciled: false, ...overrides }),
      );
      // No frame said what the round wrote or how it was settled (a stopped round may have
      // been refunded): the file tree and the open file are re-read anyway.
      expect(mocks.triggerFileTreeRefresh).toHaveBeenCalledTimes(1);
      expect(mocks.triggerEditorRefresh).toHaveBeenCalledWith('file-open');
    });

    it.each([
      ['makes no claim about the count when the round ended without a connection', true, false],
      ['says the message counted when the stop was settled on the connection', false, true],
    ])('the stop note %s', async (_label, inBackground, saysCounted) => {
      await sendOneMessage();
      act(() => {
        mocks.streamOptions?.onSessionStarted?.('sess-1');
      });
      if (inBackground) {
        await setStream({ isStreaming: true, backgroundRun: 'running', isStopping: true });
        concludeBackgroundRun(concluded({ stopRequested: true }));
      }
      act(() => {
        mocks.streamOptions?.onComplete?.([], { partial: true, stoppedByAuthor: true, producedOutput: true });
      });
      await setStream({});

      const note = await screen.findByTestId('chat-user-stop-note');
      expect(note).toHaveTextContent('chat:panel.userStopped');
      if (saysCounted) expect(note).toHaveTextContent('chat:panel.userStoppedCounted');
      else expect(note).not.toHaveTextContent('chat:panel.userStoppedCounted');
    });

    it('treats a run that was never seen alive like a plain disconnect: the error card shows and one delayed read follows', async () => {
      await sendOneMessage();
      await setStream({ isStreaming: true, backgroundRun: 'checking' });
      const historyReadsBefore = mocks.getRecentMessages.mock.calls.length;
      vi.useFakeTimers();

      // An older server cancelled the round with its connection: the first status check said idle.
      concludeBackgroundRun(concluded({ wasRunning: false, durationMs: 300 }));
      await advance(0);

      expect(mocks.getRecentMessages).toHaveBeenCalledTimes(historyReadsBefore);
      expect(screen.getByRole('alert')).toHaveTextContent(DROP_MESSAGE);
      expect(screen.getByRole('button', { name: 'common:retry' })).toBeInTheDocument();
      expect(screen.queryByTestId('background-run-notice')).toBeNull();

      await advance(SSE_DISCONNECT_RECONCILE_DELAY_MS);
      expect(mocks.getRecentMessages).toHaveBeenCalledTimes(historyReadsBefore + 1);
      await advance(SSE_DISCONNECT_RECONCILE_DELAY_MS * 4);
      expect(mocks.getRecentMessages).toHaveBeenCalledTimes(historyReadsBefore + 1);
      expect(mocks.trackBackgroundRunConcluded).toHaveBeenCalledWith(
        expect.objectContaining({ wasRunning: false, reconciled: false }),
      );
    });

    it('drops the pending looks when the author switches project', async () => {
      await sendOneMessage();
      await setStream({ isStreaming: true, backgroundRun: 'running' });
      vi.useFakeTimers();

      concludeBackgroundRun(concluded());
      await advance(0);
      act(() => {
        stores.setStream({ ...IDLE_STREAM });
        stores.setProjectId('proj-2');
      });
      await advance(SSE_DISCONNECT_RECONCILE_DELAY_MS * 4);

      expect(mocks.getRecentMessages.mock.calls.filter(([projectId]) => projectId === 'proj-1')).toHaveLength(2);
      expect(screen.queryByTestId('background-run-notice')).toBeNull();
      expect(mocks.clearError).not.toHaveBeenCalled();
    });

    it('reports a second stop press without waiting for an error', async () => {
      await sendOneMessage();
      await setStream({ isStreaming: true, backgroundRun: 'running' });

      act(() => {
        mocks.streamOptions?.onBackgroundRunConcluded?.(concluded({ outcome: 'local', stopRequested: true }));
      });

      expect(mocks.trackBackgroundRunConcluded).toHaveBeenCalledWith(
        expect.objectContaining({ projectId: 'proj-1', outcome: 'local', reconciled: false }),
      );
    });
  });

  describe('the message that started the round', () => {
    it('is kept in this browser while the round runs, and forgotten when the round completes', async () => {
      await sendOneMessage();

      expect(readPendingAgentRun()).toMatchObject({
        userId: 'user-1',
        projectId: 'proj-1',
        token: RUN_TOKEN,
        message: 'Write chapter 1',
      });

      await act(async () => {
        mocks.streamOptions?.onComplete?.([], { sessionId: 'sess-1' });
      });

      expect(readPendingAgentRun()).toBeNull();
    });
  });

  describe('after a reload', () => {
    const pendingRecord = (overrides: Record<string, unknown> = {}) => ({
      userId: 'user-1',
      projectId: 'proj-1',
      token: RUN_TOKEN,
      message: 'Write the storm scene',
      startedAt: Date.now() - 20_000,
      ...overrides,
    });

    it('follows a round of this project that is still running and shows the message that started it', async () => {
      writePendingAgentRun(pendingRecord());
      mocks.fetchAgentRunStatus.mockResolvedValue(runningIn('proj-1'));

      renderChatPanel();

      await waitFor(() => expect(mocks.attachBackgroundRun).toHaveBeenCalledTimes(1));
      // Asked about the account, read-only: the reloaded tab knows no run id.
      expect(mocks.fetchAgentRunStatus).toHaveBeenCalledWith();
      expect(mocks.attachBackgroundRun).toHaveBeenCalledWith({
        agentRunId: 'run-7',
        clientRunToken: RUN_TOKEN,
        sessionId: 'sess-7',
      });
      expect(mocks.startStream).not.toHaveBeenCalled();

      // The hook now follows the run.
      await setStream({ isStreaming: true, backgroundRun: 'running' });
      expect(screen.getByTestId('background-run-notice')).toHaveAttribute('data-state', 'running');
      const bubbles = screen.getByTestId('mock-message-list').querySelectorAll('[data-role="user"]');
      expect(bubbles).toHaveLength(1);
      expect(bubbles[0]).toHaveTextContent('Write the storm scene');
      expect(readPendingAgentRun()).not.toBeNull();
    });

    it('follows the round without a message when another device started it', async () => {
      mocks.fetchAgentRunStatus.mockResolvedValue(runningIn('proj-1'));
      mocks.getRecentMessages.mockResolvedValue(persistedRound);

      renderChatPanel();

      await waitFor(() => expect(mocks.attachBackgroundRun).toHaveBeenCalledTimes(1));
      await setStream({ isStreaming: true, backgroundRun: 'running' });
      expect(screen.getByTestId('mock-message-list').querySelectorAll('[data-role="user"]')).toHaveLength(1);
      expect(screen.getByTestId('mock-message-list')).toHaveTextContent('Write chapter 1');
    });

    it.each([
      ['an earlier round', { token: '11111111-2222-3333-4444-555555555555' }],
      ['another account', { userId: 'user-2' }],
    ])('does not show a remembered message that belongs to %s', async (_label, overrides) => {
      writePendingAgentRun(pendingRecord(overrides));
      mocks.fetchAgentRunStatus.mockResolvedValue(runningIn('proj-1'));

      renderChatPanel();

      await waitFor(() => expect(mocks.attachBackgroundRun).toHaveBeenCalledTimes(1));
      await setStream({ isStreaming: true, backgroundRun: 'running' });
      expect(document.body).not.toHaveTextContent('Write the storm scene');
    });

    it('shows nothing when the running round belongs to another project', async () => {
      writePendingAgentRun(pendingRecord({ projectId: 'proj-2' }));
      mocks.fetchAgentRunStatus.mockResolvedValue(runningIn('proj-2'));

      renderChatPanel();
      await waitFor(() => expect(mocks.fetchAgentRunStatus).toHaveBeenCalledTimes(1));
      await act(async () => {});

      expect(mocks.attachBackgroundRun).not.toHaveBeenCalled();
      expect(screen.queryByTestId('background-run-notice')).toBeNull();
      expect(document.body).not.toHaveTextContent('Write the storm scene');
      // That project's panel still needs the record.
      expect(readPendingAgentRun()).toMatchObject({ projectId: 'proj-2', token: RUN_TOKEN });
    });

    it('shows nothing and forgets the message when no round is running', async () => {
      writePendingAgentRun(pendingRecord());

      renderChatPanel();
      await waitFor(() => expect(mocks.fetchAgentRunStatus).toHaveBeenCalledTimes(1));
      await act(async () => {});

      expect(mocks.attachBackgroundRun).not.toHaveBeenCalled();
      expect(document.body).not.toHaveTextContent('Write the storm scene');
      expect(readPendingAgentRun()).toBeNull();
    });

    it('forgets a remembered message that is too old to belong to a live round', async () => {
      writePendingAgentRun(pendingRecord({ startedAt: Date.now() - PENDING_AGENT_RUN_MAX_AGE_MS - 1000 }));
      mocks.fetchAgentRunStatus.mockResolvedValue({ state: 'busy', run: null });

      renderChatPanel();
      await waitFor(() => expect(mocks.fetchAgentRunStatus).toHaveBeenCalledTimes(1));
      await act(async () => {});

      expect(readPendingAgentRun()).toBeNull();
      expect(mocks.attachBackgroundRun).not.toHaveBeenCalled();
    });

    it('keeps the remembered message when the server cannot be asked', async () => {
      writePendingAgentRun(pendingRecord());
      mocks.fetchAgentRunStatus.mockResolvedValue(null);

      renderChatPanel();
      await waitFor(() => expect(mocks.fetchAgentRunStatus).toHaveBeenCalledTimes(1));
      await act(async () => {});

      expect(mocks.attachBackgroundRun).not.toHaveBeenCalled();
      expect(readPendingAgentRun()).toMatchObject({ token: RUN_TOKEN });
    });
  });

  describe('when a send is refused because a round is still running', () => {
    it.each(['ERR_ACCOUNT_RUNS_BUSY', 'ERR_SESSION_BUSY'])(
      'asks which round that is and follows it when it belongs to this project (%s)',
      async (code) => {
        // The round still running was sent earlier from this browser.
        writePendingAgentRun({
          userId: 'user-1',
          projectId: 'proj-1',
          token: RUN_TOKEN,
          message: 'Write the storm scene',
          startedAt: Date.now() - 20_000,
        });
        // The mount-time check could not reach the server, so the round was not shown yet.
        mocks.fetchAgentRunStatus.mockResolvedValueOnce(null);
        mocks.startStream.mockReturnValue('99999999-8888-7777-6666-555555555555');
        await sendOneMessage();
        expect(readPendingAgentRun()).toMatchObject({ token: '99999999-8888-7777-6666-555555555555' });
        mocks.fetchAgentRunStatus.mockResolvedValue(runningIn('proj-1'));

        // The refusal comes back over the network, then the hook ends the refused round.
        await act(async () => {
          await new Promise((resolve) => setTimeout(resolve, 0));
        });
        act(() => {
          mocks.streamOptions?.onError?.('Another round is still running.', code, true);
          mocks.streamOptions?.onComplete?.([], { partial: true, sessionId: 'sess-1' });
        });

        await waitFor(() => expect(mocks.attachBackgroundRun).toHaveBeenCalledTimes(1));
        expect(mocks.fetchAgentRunStatus).toHaveBeenCalledTimes(2);
        expect(mocks.attachBackgroundRun).toHaveBeenCalledWith({
          agentRunId: 'run-7',
          clientRunToken: RUN_TOKEN,
          sessionId: 'sess-7',
        });
        // The refused send did not replace the running round's remembered message.
        expect(readPendingAgentRun()).toMatchObject({ token: RUN_TOKEN, message: 'Write the storm scene' });
        expect(screen.getByTestId('mock-message-list')).toHaveTextContent('Write the storm scene');
        // The refused message was not sent a second time.
        expect(mocks.startStream).toHaveBeenCalledTimes(1);
      },
    );

    it('does not follow a round that belongs to an earlier conversation', async () => {
      // The panel moved on to a new conversation while the earlier round was wrapping up.
      // Following it would put the earlier conversation back under the next message.
      mocks.fetchAgentRunStatus.mockResolvedValueOnce(null);
      await sendOneMessage();
      act(() => {
        mocks.streamOptions?.onSessionStarted?.('sess-new');
      });
      mocks.fetchAgentRunStatus.mockResolvedValue(runningIn('proj-1'));

      await act(async () => {
        await new Promise((resolve) => setTimeout(resolve, 0));
      });
      act(() => {
        mocks.streamOptions?.onError?.('Another round is still running.', 'ERR_ACCOUNT_RUNS_BUSY', true);
        mocks.streamOptions?.onComplete?.([], { partial: true, sessionId: 'sess-new' });
      });
      await waitFor(() => expect(mocks.fetchAgentRunStatus).toHaveBeenCalledTimes(2));
      await act(async () => {
        await new Promise((resolve) => setTimeout(resolve, 0));
      });

      expect(mocks.attachBackgroundRun).not.toHaveBeenCalled();
    });

    it('does not ask after other errors', async () => {
      await sendOneMessage();

      act(() => {
        mocks.streamOptions?.onError?.('Server error', 'ERR_INTERNAL', true);
      });
      await act(async () => {});

      expect(mocks.fetchAgentRunStatus).toHaveBeenCalledTimes(1);
      expect(mocks.attachBackgroundRun).not.toHaveBeenCalled();
    });
  });
});
