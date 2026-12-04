import { act, fireEvent, render as rtlRender, screen, waitFor } from '@testing-library/react';
import type { RenderOptions } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { StrictMode, useState } from 'react';
import type { ComponentProps, ReactElement, ReactNode } from 'react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { SimpleEditor } from '../SimpleEditor';
import { MobileLayoutProvider, useMobileLayout } from '../../contexts/MobileLayoutContext';
import { toast } from '../../lib/toast';
import type { DiffReviewState } from '../../types';
import { BEFORE_CHUNK_RELOAD_EVENT, readEditorDraftSnapshot } from '../../lib/editorDraftRecovery';
import { setOpenEditorFlush } from '../../lib/editorSaveTracker';

vi.mock('../../lib/subscriptionApi', () => ({
  subscriptionQueryKeys: {
    status: () => ['subscription-status', 'test-user'],
    quota: () => ['subscription-quota', 'test-user'],
    quotaLite: () => ['quota', 'test-user'],
  },
}));

let testQueryClient: QueryClient;
const QueryWrapper = ({ children }: { children: ReactNode }) => (
  <QueryClientProvider client={testQueryClient}>{children}</QueryClientProvider>
);
const render = (ui: ReactElement, options?: Omit<RenderOptions, 'wrapper'>) =>
  rtlRender(ui, { wrapper: QueryWrapper, ...options });

const quotaPayload = (limit: number) => ({
  ai_conversations: { used: 2, limit, remaining: limit === -1 ? -1 : limit - 2, reset_at: null },
});

vi.mock('../../contexts/TextQuoteContext', () => ({ useTextQuote: () => ({ addQuote: vi.fn() }) }));

let mockPinchZoom = 1;
vi.mock('../../hooks/useGestures', () => ({
  usePinchZoom: () => ({ zoom: mockPinchZoom, bind: () => ({}), resetZoom: vi.fn() }),
}));

vi.mock('react-i18next', () => ({
  useTranslation: () => ({
    t: (key: string, fallback?: string | Record<string, unknown>) =>
      typeof fallback === 'string' ? fallback : fallback ? `${key}:${JSON.stringify(fallback)}` : key,
  }),
}));

vi.mock('../FileVersionHistory', () => ({ FileVersionHistory: () => null }));
vi.mock('../InlineDiffEditor', () => ({ InlineDiffEditor: () => null }));
vi.mock('../DiffToolbar', () => ({ DiffToolbar: () => null }));
vi.mock('../DiffReviewSplitView', () => ({ DiffReviewSplitView: () => <div data-testid="paragraph-review" /> }));
vi.mock('../SelectionToolbar', () => ({
  SelectionToolbar: ({ onAdd, position }: { onAdd: () => void; position: { x: number; y: number } | null }) => (
    <button type="button" onClick={onAdd} data-pos-x={position?.x ?? ''} data-pos-y={position?.y ?? ''}>
      quote-to-chat
    </button>
  ),
}));

type EditorProps = ComponentProps<typeof SimpleEditor>;
const SAVED_OK = { outcome: 'saved' as const, updatedAt: '2026-10-06T10:00:00.000002' };
const DRAFT_SCOPE = { userId: 'user-1', projectId: 'project-1', fileId: 'file-1' };
const RECOVERED_DRAFT = {
  capturedAt: '2026-10-07T08:00:00.000Z',
  serverTitle: 'Server chapter',
  serverContent: 'Server body',
};

const baseProps = (overrides: Partial<EditorProps> = {}): EditorProps => ({
  projectId: 'project-1',
  fileId: 'file-1',
  fileType: 'draft',
  title: 'File 1',
  content: 'Hello world',
  onTitleChange: vi.fn(),
  onContentChange: vi.fn(),
  onSave: vi.fn().mockResolvedValue(SAVED_OK),
  ...overrides,
});

const StatefulEditor = ({ initialContent = 'Server body', ...rest }: Partial<EditorProps> & { initialContent?: string }) => {
  const [content, setContent] = useState(initialContent);
  return <SimpleEditor {...baseProps({ userId: 'user-1', baseUpdatedAt: 'server-v1', title: 'Chapter', ...rest })} content={content} onContentChange={setContent} />;
};

const getBody = () => screen.getByPlaceholderText('editor:placeholder.contentPlaceholder') as HTMLTextAreaElement;
const getTitle = () => screen.getByPlaceholderText('editor:placeholder.titlePlaceholder') as HTMLInputElement;

const reviewState = (origin: DiffReviewState['origin']): DiffReviewState => ({
  isReviewing: true,
  fileId: 'file-1',
  originalContent: 'Original paragraph.\n\nSecond original paragraph.',
  modifiedContent: 'Polished paragraph.\n\nSecond polished paragraph.',
  pendingEdits: [{ id: 'edit-0', op: 'replace', oldText: 'Original paragraph.', newText: 'Polished paragraph.', status: 'pending' }],
  origin,
});

const selectText = (textarea: HTMLTextAreaElement) => {
  textarea.focus();
  textarea.setSelectionRange(0, 5);
  fireEvent.select(textarea);
  fireEvent.mouseUp(textarea);
};

const mockScrollHeight = (textarea: HTMLTextAreaElement, getMeasured: () => number, onZeroRead?: () => void) => {
  Object.defineProperty(textarea, 'scrollHeight', {
    configurable: true,
    get: () => {
      if (textarea.style.height === '0px') {
        onZeroRead?.();
        return getMeasured();
      }
      return Math.max(Number.parseFloat(textarea.style.height || '0'), getMeasured());
    },
  });
};

const installMockResizeObserver = () => {
  const original = globalThis.ResizeObserver;
  let callback: ResizeObserverCallback | null = null;
  const observe = vi.fn();
  const disconnect = vi.fn();
  globalThis.ResizeObserver = class {
    constructor(cb: ResizeObserverCallback) { callback = cb; }
    observe = observe;
    unobserve = vi.fn();
    disconnect = disconnect;
  } as unknown as typeof ResizeObserver;
  return {
    observe,
    disconnect,
    trigger: (width: number, height: number) =>
      act(() => { callback?.([{ contentRect: { width, height } } as ResizeObserverEntry], {} as ResizeObserver); }),
    restore: () => { globalThis.ResizeObserver = original; },
  };
};

describe('SimpleEditor', () => {
  const mockRaf = () =>
    vi.spyOn(window, 'requestAnimationFrame').mockImplementation((cb: FrameRequestCallback) => { cb(0); return 0; });

  beforeEach(() => {
    vi.clearAllMocks();
    mockPinchZoom = 1;
    localStorage.clear();
    testQueryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  });

  afterEach(() => {
    vi.restoreAllMocks();
    vi.useRealTimers();
  });

  it('keeps save conflicts in the paragraph comparison', async () => {
    render(
      <SimpleEditor
        {...baseProps({ title: 'Draft', content: 'Original paragraph.\n\nSecond original paragraph.' })}
        diffReviewState={reviewState('conflict')}
        onAcceptEdit={vi.fn()}
        onRejectEdit={vi.fn()}
        onResetEdit={vi.fn()}
      />,
    );
    expect(await screen.findByTestId('paragraph-review')).toBeInTheDocument();
    expect(screen.queryByRole('region', { name: 'editor:naturalPolishCandidate' })).not.toBeInTheDocument();
  });

  it('shows successful save status after StrictMode effect replay', async () => {
    const onSave = vi.fn().mockResolvedValue(SAVED_OK);
    render(<StrictMode><StatefulEditor fileId="strict-file" title="Draft" initialContent="Original" onSave={onSave} /></StrictMode>);
    fireEvent.change(getBody(), { target: { value: 'Edited content' } });
    fireEvent.click(screen.getByRole('button', { name: 'editor:save' }));
    await waitFor(() => expect(onSave).toHaveBeenCalledTimes(1));
    await waitFor(() => expect(screen.queryByText('editor:unsaved')).not.toBeInTheDocument());
    expect(screen.getByText('editor:savedJustNow')).toBeInTheDocument();
  });

  describe('Draft recovery & exit capture', () => {
    it('captures the latest dirty draft synchronously on chunk reload and on ordinary page exit, and skips when clean', () => {
      const { unmount } = render(<SimpleEditor {...baseProps({ userId: 'user-1', title: 'Chapter', content: 'Server body' })} />);
      window.dispatchEvent(new CustomEvent(BEFORE_CHUNK_RELOAD_EVENT));
      expect(readEditorDraftSnapshot(localStorage, DRAFT_SCOPE)).toBeNull();
      unmount();

      const view1 = render(<StatefulEditor />);
      fireEvent.change(getTitle(), { target: { value: 'Latest unsaved title' } });
      fireEvent.change(getBody(), { target: { value: 'Latest unsaved body' } });
      const captureEvent = new CustomEvent(BEFORE_CHUNK_RELOAD_EVENT, { cancelable: true });
      window.dispatchEvent(captureEvent);
      expect(readEditorDraftSnapshot(localStorage, DRAFT_SCOPE)).toMatchObject({
        title: 'Latest unsaved title', content: 'Latest unsaved body', baseUpdatedAt: 'server-v1', reason: 'chunk-reload',
      });
      expect(captureEvent.defaultPrevented).toBe(false);
      view1.unmount();

      localStorage.clear();
      render(<StatefulEditor />);
      fireEvent.change(getBody(), { target: { value: 'Typed immediately before refresh' } });
      window.dispatchEvent(new Event('beforeunload'));
      expect(readEditorDraftSnapshot(localStorage, DRAFT_SCOPE)).toMatchObject({
        content: 'Typed immediately before refresh', reason: 'page-exit',
      });
    });

    it.each([
      { label: 'chunk-reload', makeEvent: () => new CustomEvent(BEFORE_CHUNK_RELOAD_EVENT, { cancelable: true }) },
      { label: 'beforeunload', makeEvent: () => new Event('beforeunload', { cancelable: true }) as BeforeUnloadEvent },
    ])('prevents default and keeps editing available on $label when storage fails', ({ makeEvent }) => {
      const storageSpy = vi.spyOn(localStorage, 'setItem').mockImplementation(() => { throw new Error('storage unavailable'); });
      render(<StatefulEditor />);
      const textarea = getBody();
      fireEvent.change(textarea, { target: { value: 'Still editable' } });

      const evt = makeEvent();
      expect(() => window.dispatchEvent(evt)).not.toThrow();
      expect(evt.defaultPrevented).toBe(true);
      expect(textarea).toHaveValue('Still editable');
      expect(storageSpy).toHaveBeenCalled();
    });

    it('writes only one snapshot when chunk recovery proceeds into beforeunload/pagehide, and writes again after subsequent edit', () => {
      const setItemSpy = vi.spyOn(localStorage, 'setItem');
      render(<StatefulEditor />);
      fireEvent.change(getBody(), { target: { value: 'Latest body' } });

      window.dispatchEvent(new CustomEvent(BEFORE_CHUNK_RELOAD_EVENT, { cancelable: true }));
      window.dispatchEvent(new Event('beforeunload', { cancelable: true }));
      window.dispatchEvent(new Event('pagehide'));
      expect(setItemSpy).toHaveBeenCalledTimes(1);
      expect(readEditorDraftSnapshot(localStorage, DRAFT_SCOPE)).toMatchObject({ reason: 'chunk-reload' });

      fireEvent.change(getBody(), { target: { value: 'Edited again after a canceled exit' } });
      window.dispatchEvent(new Event('beforeunload', { cancelable: true }));
      expect(setItemSpy).toHaveBeenCalledTimes(2);
      expect(readEditorDraftSnapshot(localStorage, DRAFT_SCOPE)).toMatchObject({
        content: 'Edited again after a canceled exit', reason: 'page-exit',
      });
    });

    it('restores a recovered draft as dirty without auto-saving until edited again', async () => {
      vi.useFakeTimers();
      const onSave = vi.fn().mockResolvedValue({ outcome: 'saved', updatedAt: 'server-v2' });
      render(<StatefulEditor initialContent="Recovered body" title="Recovered chapter" recoveredDraft={RECOVERED_DRAFT} onSave={onSave} />);

      expect(screen.getByText('editor:unsaved')).toBeInTheDocument();
      await act(async () => vi.advanceTimersByTimeAsync(10_000));
      expect(onSave).not.toHaveBeenCalled();

      fireEvent.change(getBody(), { target: { value: 'Recovered body edited again' } });
      await act(async () => vi.advanceTimersByTimeAsync(3000));
      expect(onSave).toHaveBeenCalledOnce();
      expect(onSave).toHaveBeenCalledWith(expect.objectContaining({ content: 'Recovered body edited again', baseUpdatedAt: 'server-v1' }));
    });

    it.each([false, true])('keeps a restored draft local on unmount without saving it (pagehide: %s)', async (pagehide) => {
      const onSave = vi.fn().mockResolvedValue({ outcome: 'saved', updatedAt: 'server-v3' });
      const { unmount } = render(
        <SimpleEditor
          {...baseProps({
            userId: 'user-1', baseUpdatedAt: 'newer-server-v2', title: 'Recovered chapter',
            content: 'Recovered body chosen after comparing the newer server version',
            recoveredDraft: { ...RECOVERED_DRAFT, serverTitle: 'Newer server chapter', serverContent: 'Newer server body' },
            onSave, onFlushReady: vi.fn(),
          })}
        />,
      );
      if (pagehide) window.dispatchEvent(new Event('pagehide'));
      unmount();
      await act(async () => Promise.resolve());

      expect(onSave).not.toHaveBeenCalled();
      expect(readEditorDraftSnapshot(localStorage, DRAFT_SCOPE)).toMatchObject({
        title: 'Recovered chapter',
        content: 'Recovered body chosen after comparing the newer server version',
        baseUpdatedAt: 'newer-server-v2',
        reason: 'page-exit',
      });
    });

    it('does not report a restored draft as server-saved on flush but permits explicit save, and returns clean when discarded', async () => {
      const onSave = vi.fn().mockResolvedValue({ outcome: 'saved', updatedAt: 'server-v3' });
      const onFlushReady = vi.fn();
      const props = baseProps({ userId: 'user-1', baseUpdatedAt: 'newer-server-v2', onSave, onFlushReady });
      const { unmount } = render(
        <SimpleEditor {...props} title="Recovered chapter" content="Recovered body" recoveredDraft={RECOVERED_DRAFT} />,
      );

      await act(async () => { expect(await onFlushReady.mock.calls.at(-1)?.[0]()).toBe('failed'); });
      expect(onSave).not.toHaveBeenCalled();
      expect(screen.getByText('editor:unsaved')).toBeInTheDocument();

      fireEvent.click(screen.getByRole('button', { name: 'editor:save' }));
      await waitFor(() => expect(screen.queryByText('editor:unsaved')).not.toBeInTheDocument());
      expect(onSave).toHaveBeenCalledWith(expect.objectContaining({ content: 'Recovered body', baseUpdatedAt: 'newer-server-v2' }));
      unmount();

      onSave.mockClear();
      const view2 = render(<SimpleEditor {...props} title="Recovered chapter" content="Recovered body" recoveredDraft={RECOVERED_DRAFT} />);
      expect(screen.getByText('editor:unsaved')).toBeInTheDocument();
      view2.rerender(<SimpleEditor {...props} title="Server chapter" content="Server body" />);
      expect(screen.queryByText('editor:unsaved')).not.toBeInTheDocument();
      expect(screen.getByRole('button', { name: 'editor:save' })).toBeDisabled();
      expect(onSave).not.toHaveBeenCalled();
    });
  });

  describe('Natural polish, footer & metadata', () => {
    const renderPolishable = (onNaturalPolish = vi.fn(), content = 'Hello world', extra: Partial<EditorProps> = {}) => {
      render(<SimpleEditor {...baseProps({ content, onNaturalPolish, ...extra })} />);
      return getBody();
    };

    it('polishes full long chapter when nothing is selected (no 6,000-char wall) and sends selectedText on Ctrl/Cmd+Shift+R', async () => {
      const onNaturalPolish = vi.fn();
      const { unmount } = render(<SimpleEditor {...baseProps({ content: '文'.repeat(7500), onNaturalPolish })} />);
      const button = screen.getByRole('button', { name: 'editor:naturalPolish' });
      expect(button).toBeEnabled();
      expect(button).toHaveAttribute('title', 'editor:naturalPolishTooltip');
      fireEvent.click(button);
      await waitFor(() => expect(onNaturalPolish).toHaveBeenCalledWith({
        projectId: 'project-1', fileId: 'file-1', fileType: 'draft', fileTitle: 'File 1', selectedText: undefined,
      }));
      unmount();

      onNaturalPolish.mockClear();
      const textarea = renderPolishable(onNaturalPolish);
      selectText(textarea);
      expect(screen.getByRole('button', { name: 'editor:naturalPolishSelection' }))
        .toHaveAttribute('title', 'editor:naturalPolishTooltipSelection');
      fireEvent.keyDown(textarea, { key: 'R', code: 'KeyR', ctrlKey: true, shiftKey: true });
      await waitFor(() => expect(onNaturalPolish).toHaveBeenCalledWith({
        projectId: 'project-1', fileId: 'file-1', fileType: 'draft', fileTitle: 'File 1', selectedText: 'Hello',
      }));
      expect(textarea.selectionStart).toBe(textarea.selectionEnd);
    });

    it('flushes dirty edits BEFORE dispatching natural polish to Agent', async () => {
      const order: string[] = [];
      const onSave = vi.fn(async () => { order.push('save'); return SAVED_OK; });
      const onNaturalPolish = vi.fn(() => { order.push('polish'); });
      render(<StatefulEditor initialContent="Hello world" title="File 1" onSave={onSave} onNaturalPolish={onNaturalPolish} />);
      fireEvent.change(getBody(), { target: { value: 'Hello updated draft' } });
      fireEvent.click(screen.getByRole('button', { name: 'editor:naturalPolish' }));

      await waitFor(() => expect(onNaturalPolish).toHaveBeenCalledTimes(1));
      expect(order).toEqual(['save', 'polish']);
      expect(onSave).toHaveBeenCalledWith(expect.objectContaining({ content: 'Hello updated draft' }));
    });

    it.each([
      { flushResult: 'failed' as const, expectToast: true },
      { flushResult: 'conflict' as const, expectToast: false },
    ])('aborts natural polish on $flushResult flush (toast: $expectToast)', async ({ flushResult, expectToast }) => {
      const toastErrorSpy = vi.spyOn(toast, 'error').mockImplementation(() => {});
      const onNaturalPolish = vi.fn();
      const flushHook = vi.fn().mockResolvedValue(flushResult);
      setOpenEditorFlush(flushHook, undefined, () => 'file-1');
      try {
        renderPolishable(onNaturalPolish);
        fireEvent.click(screen.getByRole('button', { name: 'editor:naturalPolish' }));
        await waitFor(() => expect(flushHook).toHaveBeenCalledTimes(1));
        expect(onNaturalPolish).not.toHaveBeenCalled();
        if (expectToast) expect(toastErrorSpy).toHaveBeenCalledWith('editor:naturalPolishSaveFailed');
        else expect(toastErrorSpy).not.toHaveBeenCalled();
      } finally {
        setOpenEditorFlush(null, flushHook);
        toastErrorSpy.mockRestore();
      }
    });

    it.each([
      { label: 'empty', overrides: { content: '   ' } },
      { label: 'isStreaming', overrides: { isStreaming: true } },
      { label: 'isChatStreaming', overrides: { isChatStreaming: true } },
      { label: 'readOnly', overrides: { readOnly: true } },
    ])('disables natural polish when $label', ({ overrides }) => {
      render(<SimpleEditor {...baseProps(overrides)} />);
      expect(screen.getByRole('button', { name: 'editor:naturalPolish' })).toBeDisabled();
    });

    it('switches to mobile chat tab after polish, clears stale selection on panel switch, and clears selection after quoting', async () => {
      const onNaturalPolish = vi.fn();
      const PanelTabs = () => {
        const { activePanel, switchToChat, switchToEditor } = useMobileLayout();
        return (
          <>
            <span data-testid="active-mobile-panel">{activePanel}</span>
            <button type="button" onClick={switchToChat}>tab-chat</button>
            <button type="button" onClick={switchToEditor}>tab-editor</button>
          </>
        );
      };
      const { unmount } = render(
        <MobileLayoutProvider isMobile>
          <PanelTabs />
          <SimpleEditor {...baseProps({ onNaturalPolish })} />
        </MobileLayoutProvider>,
      );
      const mobileTextarea = getBody();
      selectText(mobileTextarea);
      fireEvent.click(screen.getByRole('button', { name: 'tab-chat' }));
      fireEvent.click(screen.getByRole('button', { name: 'tab-editor' }));
      expect(mobileTextarea.selectionStart).toBe(mobileTextarea.selectionEnd);

      fireEvent.click(screen.getByRole('button', { name: 'editor:naturalPolish' }));
      await waitFor(() => expect(onNaturalPolish).toHaveBeenCalledWith(expect.objectContaining({ fileId: 'file-1', selectedText: undefined })));
      expect(screen.getByTestId('active-mobile-panel')).toHaveTextContent('chat');
      unmount();

      const textarea = renderPolishable(vi.fn());
      selectText(textarea);
      expect(screen.getByRole('button', { name: 'editor:naturalPolishSelection' })).toBeInTheDocument();
      fireEvent.click(await screen.findByRole('button', { name: 'quote-to-chat' }));
      expect(screen.queryByRole('button', { name: 'quote-to-chat' })).not.toBeInTheDocument();
      expect(textarea.selectionStart).toBe(textarea.selectionEnd);
      expect(screen.getByRole('button', { name: 'editor:naturalPolish' })).toBeInTheDocument();
    });

    it('updates natural polish tooltip from quota cache (free vs unlimited) and renders footer metadata quietly', async () => {
      const toastInfoSpy = vi.spyOn(toast, 'info').mockImplementation(() => {});
      const { unmount } = render(<SimpleEditor {...baseProps({ content: '　　灯芯烧得只剩一指长。\n　　三年来，他头一回觉得心里有底。\n\n　　门被轻轻叩了两下。\n' })} />);
      const polishBtn = screen.getByRole('button', { name: 'editor:naturalPolish' });
      expect(polishBtn).toHaveAttribute('title', 'editor:naturalPolishTooltip');
      expect(screen.getByRole('button', { name: 'editor:history' })).toHaveAttribute('title', 'versions:title');
      expect(screen.getByTestId('editor-paragraph-count')).toHaveTextContent('3');
      const wordCount = screen.getByTestId('editor-word-count');
      expect(wordCount.tagName).toBe('SPAN');
      expect(wordCount).toHaveAttribute('title', 'editor:wordCountHint');
      fireEvent.click(wordCount);
      expect(toastInfoSpy).not.toHaveBeenCalled();

      act(() => { testQueryClient.setQueryData(['subscription-quota', 'test-user'], quotaPayload(3)); });
      await waitFor(() => expect(polishBtn).toHaveAttribute('title', 'editor:naturalPolishTooltipFree'));
      expect(polishBtn).not.toHaveTextContent('editor:naturalPolishCost');
      unmount();

      testQueryClient.setQueryData(['subscription-quota', 'test-user'], quotaPayload(-1));
      renderPolishable();
      expect(screen.getByRole('button', { name: 'editor:naturalPolish' })).toHaveAttribute('title', 'editor:naturalPolishTooltip');
      toastInfoSpy.mockRestore();
    });
  });

  describe('Dirty tracking, saving, and file switching', () => {
    it('resets dirty state on file switch and keeps dirty baseline on conflict', async () => {
      const onSave = vi.fn().mockResolvedValue({ outcome: 'conflict' });
      const props = baseProps({ content: 'Original content', onSave });
      const { rerender } = render(<SimpleEditor {...props} />);
      fireEvent.change(getBody(), { target: { value: 'Local unsaved edit' } });
      const saveBtn = screen.getByRole('button', { name: 'editor:save' });
      expect(screen.getByText('editor:unsaved')).toBeInTheDocument();
      fireEvent.click(saveBtn);
      await waitFor(() => expect(onSave).toHaveBeenCalledTimes(1));
      await waitFor(() => expect(saveBtn).toBeEnabled());
      expect(screen.getByText('editor:unsaved')).toBeInTheDocument();

      rerender(<SimpleEditor {...props} fileId="file-2" title="File 2" content="Another file content" />);
      expect(screen.queryByText('editor:unsaved')).not.toBeInTheDocument();
      expect(saveBtn).toBeDisabled();
    });

    it('does not create content version when only title changes after async file switch', async () => {
      const onSave = vi.fn().mockResolvedValue(SAVED_OK);
      const props = baseProps({ content: '11111111111111111111', onSave });
      const { rerender } = render(<SimpleEditor {...props} />);
      rerender(<SimpleEditor {...props} fileId="file-2" title="File 2" />);
      rerender(<SimpleEditor {...props} fileId="file-2" title="File 2" content="BBBBBBBBBBBBBBBBBBBBBBBBBBBBBB" />);

      fireEvent.change(getTitle(), { target: { value: 'File 2 - Renamed' } });
      fireEvent.click(screen.getByRole('button', { name: 'editor:save' }));
      await waitFor(() => expect(onSave).toHaveBeenCalledTimes(1));
      expect(onSave).toHaveBeenCalledWith(expect.objectContaining({
        fileId: 'file-2', title: 'File 2 - Renamed', content: 'BBBBBBBBBBBBBBBBBBBBBBBBBBBBBB', versionIntent: undefined,
      }));
    });

    it('keeps edits made during a deferred save dirty and resolves queued save base token against preceding save', async () => {
      vi.useFakeTimers();
      let resolveFirst: (o: { outcome: 'saved'; updatedAt: string }) => void = () => {};
      const onSave = vi.fn()
        .mockReturnValueOnce(new Promise((r) => { resolveFirst = r; }))
        .mockResolvedValueOnce(SAVED_OK);
      const { unmount } = render(<StatefulEditor initialContent="Original" baseUpdatedAt={undefined} onSave={onSave} />);
      fireEvent.change(getBody(), { target: { value: 'Submitted A' } });
      fireEvent.click(screen.getByRole('button', { name: 'editor:save' }));
      await act(async () => Promise.resolve());
      expect(onSave).toHaveBeenCalledTimes(1);

      fireEvent.change(getBody(), { target: { value: 'Typed B while saving' } });
      await act(async () => resolveFirst(SAVED_OK));
      await act(async () => { await vi.advanceTimersByTimeAsync(3000); });
      expect(onSave).toHaveBeenCalledTimes(2);
      expect(screen.queryByText('editor:unsaved')).not.toBeInTheDocument();
      unmount();
      vi.useRealTimers();

      let resolveQueuedFirst: (o: { outcome: 'saved'; updatedAt: string }) => void = () => {};
      const onQueuedSave = vi.fn()
        .mockReturnValueOnce(new Promise((r) => { resolveQueuedFirst = r; }))
        .mockResolvedValue(SAVED_OK);
      render(<StatefulEditor initialContent="Old text" title="Draft" baseUpdatedAt={undefined} onSave={onQueuedSave} />);
      const textarea = getBody();
      fireEvent.change(textarea, { target: { value: 'First saved text' } });
      fireEvent.keyDown(textarea, { key: 's', ctrlKey: true });
      await waitFor(() => expect(onQueuedSave).toHaveBeenCalledTimes(1));
      fireEvent.change(textarea, { target: { value: 'First saved text plus' } });
      fireEvent.keyDown(textarea, { key: 's', ctrlKey: true });
      expect(onQueuedSave).toHaveBeenCalledTimes(1);
      await act(async () => resolveQueuedFirst(SAVED_OK));
      await waitFor(() => expect(onQueuedSave).toHaveBeenCalledTimes(2));
      expect(onQueuedSave.mock.calls[0][0]).toMatchObject({ content: 'First saved text', baseUpdatedAt: undefined });
      expect(onQueuedSave.mock.calls[1][0]).toMatchObject({
        content: 'First saved text plus', baseUpdatedAt: SAVED_OK.updatedAt, versionIntent: { skip_version: true, word_count: 4 },
      });
    });

    it('flushes dirty snapshot when fileId changes before debounce and when editor unmounts', async () => {
      vi.useFakeTimers();
      const onSave = vi.fn().mockResolvedValue(SAVED_OK);
      const props = baseProps({ fileId: 'file-a', title: 'File A', content: 'Original A', onSave, onFlushReady: vi.fn() });
      const { rerender, unmount } = render(<SimpleEditor {...props} />);
      fireEvent.change(getBody(), { target: { value: 'Edited A' } });
      rerender(<SimpleEditor {...props} fileId="file-b" title="File B" content="Original B" />);
      await act(async () => Promise.resolve());
      expect(onSave).toHaveBeenCalledWith(expect.objectContaining({ fileId: 'file-a', title: 'File A', content: 'Edited A' }));

      onSave.mockClear();
      fireEvent.change(getBody(), { target: { value: 'Edited before navigation' } });
      unmount();
      await act(async () => Promise.resolve());
      expect(onSave).toHaveBeenCalledWith(expect.objectContaining({ fileId: 'file-b', content: 'Edited before navigation' }));
    });
  });

  describe('Layout, height, ResizeObserver, mirror, and scrolling', () => {
    it('hides textarea inner scrollbar, keeps height stable while typing, and shrinks after blur or zoom change', () => {
      mockPinchZoom = 2;
      const props = baseProps({ fileId: 'file-height', content: 'line\n'.repeat(40) });
      const { rerender } = render(<SimpleEditor {...props} />);
      const textarea = getBody();
      expect(textarea.className).toContain('overflow-y-hidden');

      let measured = 320;
      textarea.style.height = '600px';
      mockScrollHeight(textarea, () => measured);
      textarea.focus();
      fireEvent.change(textarea, { target: { value: 'Shorter content after deleting a lot of text.' } });
      expect(textarea.style.height).toBe('600px');
      fireEvent.blur(textarea);
      expect(textarea.style.height).toBe('320px');

      textarea.style.height = '760px';
      measured = 340;
      textarea.focus();
      mockPinchZoom = 1;
      rerender(<SimpleEditor {...props} />);
      expect(textarea.style.height).toBe('340px');
    });

    it('computes selection toolbar coordinates and clears/hides the mirror div immediately afterward', () => {
      vi.useFakeTimers();
      render(<SimpleEditor {...baseProps({ fileId: 'file-mirror', content: 'First paragraph\n\nSecond selected phrase in editor' })} />);
      const textarea = getBody();
      const mirror = screen.getByTestId('editor-selection-mirror') as HTMLDivElement;
      expect(mirror.style.display).toBe('none');
      expect(mirror.innerHTML).toBe('');

      const rect = { left: 100, top: 50, right: 700, bottom: 450, width: 600, height: 400, x: 100, y: 50, toJSON: () => ({}) };
      const observedMirrorStyles: string[] = [];
      vi.spyOn(textarea, 'getBoundingClientRect').mockReturnValue(rect);
      vi.spyOn(mirror, 'getBoundingClientRect').mockImplementation(() => { observedMirrorStyles.push(mirror.style.cssText); return rect; });
      const origCreate = document.createElement.bind(document);
      vi.spyOn(document, 'createElement').mockImplementation(((tag: string, opts?: ElementCreationOptions) => {
        const el = origCreate(tag, opts);
        if (tag.toLowerCase() === 'span') {
          vi.spyOn(el, 'getBoundingClientRect').mockReturnValue({
            left: 160, top: 130, right: 260, bottom: 154, width: 100, height: 24, x: 160, y: 130, toJSON: () => ({}),
          });
        }
        return el;
      }) as typeof document.createElement);

      textarea.focus();
      textarea.setSelectionRange(17, 39);
      fireEvent.select(textarea);
      act(() => { vi.advanceTimersByTime(300); });

      const toolbarButton = screen.getByRole('button', { name: 'quote-to-chat' });
      expect(toolbarButton).toHaveAttribute('data-pos-x', '210');
      expect(toolbarButton).toHaveAttribute('data-pos-y', '122');
      expect(observedMirrorStyles).toHaveLength(1);
      for (const css of ['top: 0', 'left: 0', 'pointer-events: none', 'overflow: hidden']) {
        expect(observedMirrorStyles[0]).toContain(css);
      }
      expect(mirror.innerHTML).toBe('');
      expect(mirror.style.display).toBe('none');
    });

    it('shrinks stale textarea height on ResizeObserver width change without looping, and re-binds after diff review', () => {
      const ro = installMockResizeObserver();
      try {
        const { unmount } = render(<SimpleEditor {...baseProps({ fileId: 'file-resize', content: 'line\n'.repeat(40) })} />);
        const textarea = getBody();
        expect(ro.observe).toHaveBeenCalledWith(textarea);

        let measured = 640;
        let zeroReads = 0;
        textarea.style.height = '640px';
        mockScrollHeight(textarea, () => measured, () => { zeroReads += 1; });

        ro.trigger(500, 640);
        expect(textarea.style.height).toBe('640px');
        const readsAfterInit = zeroReads;

        ro.trigger(500, 320);
        expect(zeroReads).toBe(readsAfterInit);

        textarea.focus();
        measured = 320;
        ro.trigger(900, 640);
        expect(textarea.style.height).toBe('320px');

        const readsBeforeNarrow = zeroReads;
        ro.trigger(885, 320);
        expect(zeroReads).toBe(readsBeforeNarrow);

        unmount();
        expect(ro.disconnect).toHaveBeenCalled();

        ro.observe.mockClear();
        const diffProps = baseProps({ content: 'Original paragraph.\n\nSecond original paragraph.', onAcceptEdit: vi.fn(), onRejectEdit: vi.fn(), onResetEdit: vi.fn() });
        const { rerender } = render(<SimpleEditor {...diffProps} diffReviewState={reviewState('conflict')} />);
        expect(ro.observe).not.toHaveBeenCalled();

        rerender(<SimpleEditor {...diffProps} diffReviewState={null} />);
        const remounted = getBody();
        expect(ro.observe).toHaveBeenCalledWith(remounted);
        let remountMeasured = 600;
        remounted.style.height = '600px';
        mockScrollHeight(remounted, () => remountMeasured);
        ro.trigger(500, 600);
        remountMeasured = 280;
        ro.trigger(850, 600);
        expect(remounted.style.height).toBe('280px');
      } finally {
        ro.restore();
      }
    });

    it.each([
      { label: 'scrolled away', initialTop: 1000, expectedTop: 1000 },
      { label: 'near bottom', initialTop: 1480, expectedTop: 2000 },
    ])('handles streaming auto-scroll when user is $label', async ({ initialTop, expectedTop }) => {
      const rafSpy = mockRaf();
      const props = baseProps({ content: 'line\n'.repeat(100), isStreaming: true });
      const { container, rerender } = render(<SimpleEditor {...props} />);
      const scrollContainer = container.querySelector('div.flex-1.overflow-auto') as HTMLDivElement;
      Object.defineProperty(scrollContainer, 'scrollHeight', { value: 2000, writable: true, configurable: true });
      Object.defineProperty(scrollContainer, 'clientHeight', { value: 500, writable: true, configurable: true });
      scrollContainer.scrollTop = initialTop;
      fireEvent.scroll(scrollContainer);

      rerender(<SimpleEditor {...props} content={'line\n'.repeat(120)} />);
      await waitFor(() => expect(scrollContainer.scrollTop).toBe(expectedTop));
      rafSpy.mockRestore();
    });
  });

  describe('Streaming states & keyboard/focus UX', () => {
    it('holds autosave while streaming and resumes afterward, keeping streaming preview out of save baseline', async () => {
      vi.useFakeTimers();
      const onSave = vi.fn().mockResolvedValue({ outcome: 'saved', updatedAt: 'saved-token' });
      const view = render(<StatefulEditor initialContent="Original body" title="File" baseUpdatedAt="old-token" onSave={onSave} isStreaming={false} />);
      fireEvent.change(getBody(), { target: { value: 'Author edit' } });
      await act(async () => vi.advanceTimersByTimeAsync(1000));
      view.rerender(<StatefulEditor initialContent="Original body" title="File" baseUpdatedAt="old-token" onSave={onSave} isStreaming streamingContent="AI preview" />);
      await act(async () => vi.advanceTimersByTimeAsync(10_000));
      expect(onSave).not.toHaveBeenCalled();
      expect(screen.getByText('editor:unsaved')).toBeInTheDocument();

      view.rerender(<StatefulEditor initialContent="Original body" title="File" baseUpdatedAt="old-token" onSave={onSave} isStreaming={false} />);
      expect(getBody()).toHaveValue('Author edit');
      await act(async () => vi.advanceTimersByTimeAsync(3000));
      expect(onSave).toHaveBeenCalledTimes(1);
      expect(onSave.mock.calls[0][0]).toMatchObject({ content: 'Author edit', baseUpdatedAt: 'old-token' });
      view.unmount();

      onSave.mockClear();
      const onFlushReady = vi.fn();
      const props = baseProps({ title: 'File', onSave, onFlushReady });
      const view2 = render(<SimpleEditor {...props} content="Original body" baseUpdatedAt="old-token" isStreaming streamingContent="Partial preview" />);
      expect(getBody()).toHaveValue('Partial preview');
      view2.rerender(<SimpleEditor {...props} content="Committed server body" baseUpdatedAt="new-token" isStreaming streamingContent="" serverBaseline={{ version: 1, fileId: 'file-1', title: 'File', content: 'Committed server body', updatedAt: 'new-token' }} />);
      const waitingTextarea = view2.container.querySelector('textarea') as HTMLTextAreaElement;
      expect(waitingTextarea).toHaveValue('');
      expect(waitingTextarea).toHaveAttribute('placeholder', '');
      expect(screen.queryByText('editor:unsaved')).not.toBeInTheDocument();
      await act(async () => vi.advanceTimersByTimeAsync(5000));
      await act(async () => { expect(await onFlushReady.mock.calls.at(-1)?.[0]()).toBe('saved'); });
      fireEvent.keyDown(waitingTextarea, { key: 's', ctrlKey: true });
      view2.unmount();
      await act(async () => Promise.resolve());
      expect(onSave).not.toHaveBeenCalled();
    });

    it('shows calm drafting waiting state (titled & untitled), ticks elapsed timer, and switches seamlessly to live prose', () => {
      vi.useFakeTimers();
      const props = baseProps({ title: '第一章 雨夜', content: '' });
      const view = render(<SimpleEditor {...props} isStreaming streamingContent="" />);
      const textarea = view.container.querySelector('textarea') as HTMLTextAreaElement;
      expect(textarea).toHaveAttribute('placeholder', '');
      expect(textarea).toHaveAttribute('aria-label', 'editor:placeholder.contentPlaceholder');
      expect(screen.getByRole('textbox', { name: 'editor:placeholder.contentPlaceholder' })).toBe(textarea);
      expect(screen.queryByPlaceholderText('editor:placeholder.contentPlaceholder')).not.toBeInTheDocument();

      expect(screen.getByTestId('editor-streaming-banner')).toHaveTextContent('editor:aiDraftingOpening');
      expect(screen.getByTestId('editor-streaming-banner-elapsed')).toHaveTextContent('editor:aiDraftingBannerElapsed');
      const waitingCanvas = screen.getByTestId('editor-streaming-waiting');
      expect(waitingCanvas).toHaveAttribute('aria-hidden', 'true');
      expect(waitingCanvas).toHaveTextContent('');
      expect(screen.getAllByText(/editor:aiDraftingOpening/)).toHaveLength(1);

      act(() => { vi.advanceTimersByTime(3000); });
      expect(screen.getByTestId('editor-streaming-banner-elapsed')).toHaveTextContent('editor:aiDraftingBannerElapsed:{"seconds":3}');

      view.rerender(<SimpleEditor {...props} isStreaming streamingContent="雨" />);
      expect(screen.queryByTestId('editor-streaming-waiting')).not.toBeInTheDocument();
      expect(screen.queryByTestId('editor-streaming-banner-elapsed')).not.toBeInTheDocument();
      expect(screen.getByTestId('editor-streaming-banner')).toHaveTextContent('editor:aiWriting');
      expect(textarea).toHaveValue('雨');
      view.unmount();

      render(<SimpleEditor {...baseProps({ fileId: 'file-2', title: '   ', content: '' })} isStreaming streamingContent="" />);
      expect(screen.getByTestId('editor-streaming-banner')).toHaveTextContent('editor:aiDraftingOpeningUntitled');
      expect(screen.getAllByText(/editor:aiDraftingOpeningUntitled/)).toHaveLength(1);
      expect(screen.getByTestId('editor-streaming-waiting')).toHaveTextContent('');
    });

    it('moves focus from title to body on confirmed Enter (ignoring IME), auto-focuses new titles, and explains save state tooltips', async () => {
      const { unmount } = render(<SimpleEditor {...baseProps({ fileId: 'file-3', title: 'Chapter 1', content: 'Opening line' })} />);
      const titleInput = getTitle();
      const bodyTextarea = screen.getByRole('textbox', { name: 'editor:placeholder.contentPlaceholder' });
      const saveButton = screen.getByRole('button', { name: 'editor:save' });
      expect(saveButton).toBeDisabled();
      expect(saveButton).toHaveAttribute('title', 'editor:alreadySaved');

      titleInput.focus();
      fireEvent.keyDown(titleInput, { key: 'Enter', keyCode: 229 });
      expect(titleInput).toHaveFocus();
      fireEvent.keyDown(titleInput, { key: 'Enter' });
      expect(bodyTextarea).toHaveFocus();

      fireEvent.change(bodyTextarea, { target: { value: 'Opening line edited' } });
      expect(saveButton).toBeEnabled();
      expect(saveButton.getAttribute('title')).toMatch(/^editor:saveWithShortcut:/);
      unmount();

      const onAutoFocusConsumed = vi.fn();
      const { rerender } = render(<SimpleEditor {...baseProps({ fileId: 'file-new', title: '新建章节', content: '', autoFocusTitle: true, onAutoFocusConsumed })} />);
      await waitFor(() => expect(getTitle()).toHaveFocus());
      expect(onAutoFocusConsumed).toHaveBeenCalledTimes(1);

      rerender(<SimpleEditor {...baseProps({ fileId: 'file-new', title: '新建章节', content: '正文', isStreaming: true })} />);
      const streamSaveBtn = screen.getByRole('button', { name: 'editor:save' });
      expect(streamSaveBtn).toBeDisabled();
      expect(streamSaveBtn).toHaveAttribute('title', 'editor:saveUnavailableStreaming');
    });
  });
});
