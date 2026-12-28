import React from 'react'
import { BrowserRouter, Link } from 'react-router-dom'
import { setUnprotectedDeletedDraft } from '../../lib/fileRemovalEvents'
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { act, render as rtlRender, screen, waitFor, fireEvent, within } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'

const mockFirstWork = vi.hoisted(() => ({ get: vi.fn() }))
vi.mock('../../contexts/AuthContext', () => ({ useAuth: () => ({ user: { id: 'test-user' } }) }))
const mockReportActivationEvent = vi.hoisted(() => vi.fn())
vi.mock('../../lib/activationEvents', () => ({ reportActivationEvent: mockReportActivationEvent }))
vi.mock('../../lib/firstWorkApi', async (importOriginal) => ({ ...await importOriginal<typeof import('../../lib/firstWorkApi')>(), firstWorkApi: mockFirstWork }))
const inactiveFirstWork = { status: 'ineligible', project_id: null, file_id: null, available: false, static_guidance: false, opened_at: null, first_manual_write_at: null, first_ai_requested_at: null }

const mockDraft = vi.hoisted(() => ({ draft: '', saveDraft: vi.fn(), clearDraft: vi.fn() }))
const mockStop = vi.hoisted(() => vi.fn())
const mockReset = vi.hoisted(() => vi.fn())
const mockWhenStreamClosed = vi.hoisted(() => vi.fn(async () => {}))
const mockClearError = vi.hoisted(() => vi.fn())

const mockQuota = vi.hoisted(() => ({
  value: { ai_conversations: { used: 2, limit: 10, reset_at: null } } as {
    ai_conversations: { used: number; limit: number; reset_at: string | null }
  },
}))

const mockProjectState = vi.hoisted(() => ({
  currentProjectId: 'project-1' as string | null,
  selectedItem: null as { id: string; type: string; title: string } | null,
  currentProject: { id: 'project-1', name: '外卖小哥看见倒计时' } as { id: string; name: string } | null,
  refreshProjects: vi.fn(async () => {}),
  refreshProject: vi.fn(async (_projectId: string) => {}),
  triggerFileTreeRefresh: vi.fn(),
  triggerEditorRefresh: vi.fn(),
  setSelectedItem: vi.fn(),
  setIsChatStreaming: vi.fn(),
  pendingAgentUiAction: null as {
    id: number
    projectId: string
    action: 'natural_polish'
    fileId: string
    fileType?: string
    fileTitle?: string
    selectedText?: string
  } | null,
  consumeAgentUiAction: vi.fn(),
  fileTreeVersion: 0,
}))

const mockStartStream = vi.hoisted(() => vi.fn())
const mockScrollToBottom = vi.hoisted(() => vi.fn())
const mockRollback = vi.hoisted(() => vi.fn())
const mockGetProgress = vi.hoisted(() => vi.fn(async () => [] as unknown[]))
const mockGetFile = vi.hoisted(() => vi.fn())

let testQueryClient: QueryClient
// ChatPanel is memoized without props and these tests mock its contexts as plain hooks, so
// rerendering the same element would not re-run it; a changing throwaway prop makes it read the
// updated mock state now instead of whenever some unrelated async update happens to land.
const RevisionedChatPanel = ChatPanel as unknown as React.ComponentType<{ revision: number }>
let chatPanelRevision = 0
const nextChatPanel = () => (
  <QueryClientProvider client={testQueryClient}><RevisionedChatPanel revision={++chatPanelRevision} /></QueryClientProvider>
)
const render = (ui: React.ReactElement) => {
  testQueryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  return rtlRender(<QueryClientProvider client={testQueryClient}>{ui}</QueryClientProvider>)
}

const mockAgentStreamState = vi.hoisted(() => ({
  isStreaming: false,
  isThinking: false,
  thinkingContent: '',
  error: null as string | null,
  errorCode: null as string | null,
  retryable: false,
}))

const capturedUseAgentStream = vi.hoisted(() => ({
  options: null as Record<string, unknown> | null,
}))

const chatPanelTranslations: Record<string, string> = {
  'chat:starter.quota': '今天还能免费发 {{count}} 条',
  'chat:panel.quotaExceededTitle': '今天的免费 AI 消息用完了',
  'chat:panel.quotaExceededHint': '北京时间明天 00:00 恢复。想接着写，可以开通 Pro，AI 消息不限条数。',
  'chat:panel.networkQuotaExceededTitle': '当前网络今日免费体验额度已用完',
  'chat:panel.networkQuotaExceededHint': '请明天再试（北京时间 00:00 恢复），或开通 Pro 接着写。',
  'chat:panel.notCharged': '这一轮没有改动文件，不计入今日 AI 消息。',
  'chat:panel.notChargedError': '这次出错不计入今日 AI 消息。',
  'chat:panel.notChargedStopped': '已停止，AI 还没开始生成，不计入今日 AI 消息。',
  'chat:panel.resend': '重新发送',
  'chat:panel.unanswered': '这条消息没有收到回复。',
  'chat:nextStep.novel.message': '按大纲写第一章正文',
  'dashboard:billing.ctaUpgradePro': '升级专业版',
  'home:pricingTeaser.viewPricing': '查看套餐权益',
  'chat:input.placeholderQuotaExhausted': '可先记下灵感，留在这里稍后发送…',
  'chat:input.placeholderWhileProcessing': '正在写作中，可先记下新想法…',
  'chat:tool.undo_edit': '撤销这次修改',
  'chat:actions.undo': '撤销',
  'common:cancel': '取消',
}

vi.mock('react-i18next', () => ({
  useTranslation: () => ({
    t: (key: string, options?: { defaultValue?: string; [name: string]: unknown } | string) => {
      const template = chatPanelTranslations[key] ?? (typeof options === 'string' ? options : options?.defaultValue ?? key)
      if (!options || typeof options === 'string') return template
      return template.replace(/\{\{(\w+)\}\}/g, (_m, name: string) => String(options[name] ?? ''))
    },
    i18n: { language: 'zh-CN' },
  }),
}))

vi.mock('../../contexts/ProjectContext', () => ({
  useProject: () => ({
    currentProjectId: mockProjectState.currentProjectId,
    currentProject: mockProjectState.currentProject,
    refreshProjects: mockProjectState.refreshProjects,
    refreshProject: mockProjectState.refreshProject,
    selectedItem: mockProjectState.selectedItem,
    fileTreeVersion: mockProjectState.fileTreeVersion,
    triggerFileTreeRefresh: mockProjectState.triggerFileTreeRefresh,
    triggerEditorRefresh: mockProjectState.triggerEditorRefresh,
    setIsChatStreaming: mockProjectState.setIsChatStreaming,
    pendingAgentUiAction: mockProjectState.pendingAgentUiAction,
    consumeAgentUiAction: mockProjectState.consumeAgentUiAction,
    setSelectedItem: mockProjectState.setSelectedItem,
    appendFileContent: vi.fn(),
    finishFileStreaming: vi.fn(),
    startFileStreaming: vi.fn(),
    streamingFileId: null,
  }),
}))

vi.mock('../../lib/subscriptionApi', () => ({
  subscriptionApi: {
    getQuota: vi.fn(async () => mockQuota.value),
    getStatus: vi.fn(async () => ({ tier: 'free' })),
  },
  subscriptionQueryKeys: {
    status: () => ['subscription-status', 'test-user'],
    quota: () => ['subscription-quota', 'test-user'],
    quotaLite: () => ['quota', 'test-user'],
  },
}))

const mockLayout = vi.hoisted(() => ({ isMobile: false, switchToEditor: vi.fn(), focusChatInput: vi.fn() }))
vi.mock('../../contexts/MobileLayoutContext', () => ({
  useMobileLayout: () => mockLayout,
}))

const mockAttachments = vi.hoisted(() => ({ fileIds: [] as string[], clearMaterials: vi.fn(), clearQuotes: vi.fn() }))

vi.mock('../../contexts/MaterialAttachmentContext', () => ({
  useMaterialAttachment: () => ({
    attachedFileIds: mockAttachments.fileIds,
    attachedLibraryMaterials: [],
    clearMaterials: mockAttachments.clearMaterials,
  }),
}))

vi.mock('../../contexts/TextQuoteContext', () => ({
  useTextQuote: () => ({
    quotes: [],
    clearQuotes: mockAttachments.clearQuotes,
  }),
}))

const mockStreamSnapshot = vi.hoisted(() => ({ items: [] as Array<Record<string, unknown>> }))

const streamCallbacks = {
  onStart: vi.fn(),
  onContext: vi.fn(),
  onThinking: vi.fn(),
  onThinkingContent: vi.fn(),
  onSegmentStart: vi.fn(),
  onSegmentUpdate: vi.fn(),
  onSegmentUpdateToolCalls: vi.fn(),
  onComplete: vi.fn(async () => {}),
  onError: vi.fn(),
  onToolResult: vi.fn(),
  onFileCreated: vi.fn(),
  onFileContent: vi.fn(),
  onFileContentEnd: vi.fn(),
  onFileEditStart: vi.fn(),
  onFileEditApplied: vi.fn(),
  onFileEditEnd: vi.fn(),
  onSkillMatched: vi.fn(),
  onIterationExhausted: vi.fn(),
  onWorkflowStopped: vi.fn(),
  onSessionStarted: vi.fn(),
  onSteeringReceived: vi.fn(),
}

const mockGetStreamCallbacks = vi.fn((_deps: {
  onProjectRenamed?: (projectId: string) => void
}) => streamCallbacks)

vi.mock('../../hooks/useChatStreaming', () => ({
  useChatStreaming: () => ({
    streamRenderItems: [],
    getStreamItemsSnapshot: () => mockStreamSnapshot.items.slice(),
    clearStreamItems: vi.fn(),
    editProgress: null,
    setEditProgress: vi.fn(),
    aiSuggestions: [],
    setAiSuggestions: vi.fn(),
    isRefreshingSuggestions: false,
    setIsRefreshingSuggestions: vi.fn(),
    matchedSkills: [],
    setMatchedSkills: vi.fn(),
    getStreamCallbacks: mockGetStreamCallbacks,
    clearIdleTimer: vi.fn(),
  }),
}))

vi.mock('../../hooks/useAgentStream', () => ({
  useAgentStream: (_projectId: string, options?: Record<string, unknown>) => {
    capturedUseAgentStream.options = options ?? null
    return ({
    state: {},
    startStream: mockStartStream,
    cancel: vi.fn(),
    stop: mockStop,
    isStopping: false,
    reset: mockReset,
    whenStreamClosed: mockWhenStreamClosed,
    isStreaming: mockAgentStreamState.isStreaming,
    isThinking: mockAgentStreamState.isThinking,
    thinkingContent: mockAgentStreamState.thinkingContent,
    error: mockAgentStreamState.error,
    errorCode: mockAgentStreamState.errorCode,
    retryable: mockAgentStreamState.retryable,
    clearError: mockClearError,
  })
  },
}))

vi.mock('../../hooks/useDraftPersistence', () => ({
  useDraftPersistence: () => ({
    draft: mockDraft.draft,
    saveDraft: mockDraft.saveDraft,
    clearDraft: mockDraft.clearDraft,
  }),
}))

vi.mock('../../lib/chatApi', () => ({
  getRecentMessages: vi.fn(async () => []),
  createNewSession: vi.fn(async () => ({ id: 'session-1' })),
  submitMessageFeedback: vi.fn(),
}))

vi.mock('../../lib/agentApi', () => ({
  fetchSuggestions: vi.fn(async () => []),
  // The panel asks after loading history whether a round is still running: nothing is.
  fetchAgentRunStatus: vi.fn(async () => ({ state: 'idle', run: null })),
}))

vi.mock('../../lib/api', () => ({
  fileVersionApi: { rollback: mockRollback },
  projectApi: { getProgress: mockGetProgress },
  fileApi: { get: mockGetFile },
}))

type MockMessageInputProps = {
  aiSuggestions?: string[]
  suggestionDisplayState?: string
  onSend: (message: string, selectedSkillIds: string[]) => void | Promise<void>
  disabled?: boolean
  sendDisabled?: boolean
  onBlockedSend?: () => void
  placeholder?: string
  onCancel?: () => void
  isStopping?: boolean
}

const mockMessageList = vi.fn((_props: unknown) => <div data-testid="mock-message-list" />)
const mockProjectStatusDialog = vi.hoisted(() => vi.fn())
const mockMessageInput = vi.fn((props: MockMessageInputProps) => (
  <div data-testid="mock-message-input">
    {props.onCancel && (
      <button type="button" data-testid="mock-stop-button" onClick={props.onCancel}>
        stop
      </button>
    )}
    {/* Mirrors MessageInput: drafting follows `disabled`, sending follows `sendDisabled`. */}
    <textarea data-testid="mock-input-textarea" disabled={props.disabled} placeholder={props.placeholder} />
  </div>
))
const lastMessageInputProps = () => mockMessageInput.mock.calls.at(-1)?.[0] as MockMessageInputProps

vi.mock('../MessageList', async () => {
  const { UndoBlockedContext } = await vi.importActual<typeof import('../../lib/undoneEdits')>('../../lib/undoneEdits')
  return {
    MessageList: React.forwardRef((props: unknown, ref) => {
      React.useImperativeHandle(ref, () => ({ scrollToBottom: mockScrollToBottom }))
      // The undo-blocked set ChatPanel provides to the cards (the real cards read it from context).
      const undoBlocked = React.useContext(UndoBlockedContext)
      return mockMessageList({ ...(props as object), undoBlocked })
    }),
  }
})

vi.mock('../MessageInput', () => ({
  MessageInput: (props: MockMessageInputProps) => mockMessageInput(props),
}))

vi.mock('../ToolResultCard', () => ({
  ToolResultCard: () => <div data-testid="mock-tool-result-card" />,
}))

vi.mock('../ProjectStatusDialog', () => ({
  ProjectStatusDialog: (props: { initialSection?: string; onClose: () => void }) => {
    mockProjectStatusDialog(props)
    return (
      <div data-testid="mock-project-status-dialog" data-initial-section={props.initialSection ?? ''}>
        <button type="button" onClick={props.onClose}>close-memory</button>
      </div>
    )
  },
}))

vi.mock('../subscription/QuotaBadge', () => ({
  QuotaBadge: ({ compact }: { compact?: boolean }) => (
    <div data-testid="mock-quota-badge" data-compact={String(Boolean(compact))} />
  ),
}))

const mockTrackEvent = vi.hoisted(() => vi.fn())
vi.mock('../../lib/analytics', async (importOriginal) => ({
  ...await importOriginal<typeof import('../../lib/analytics')>(),
  trackEvent: mockTrackEvent,
}))

vi.mock('../../lib/toast', () => ({
  toast: {
    success: vi.fn(),
    error: vi.fn(),
    info: vi.fn(),
  },
}))

import { ChatPanel, mergeEarlierHistoryMessages } from '../ChatPanel'
import type { Message } from '../MessageList'
import { createNewSession, getRecentMessages } from '../../lib/chatApi'

/** An earlier exchange in the chat: opening it requests suggestions (a work's empty first chat shows the starter cards instead). */
function withEarlierTurn() {
  vi.mocked(getRecentMessages).mockResolvedValueOnce([{
    id: 'msg-earlier', session_id: 'session-1', role: 'assistant', content: '上一轮的回复',
    tool_calls: null, created_at: '2026-10-05T10:00:00Z', metadata: null,
  }] as never)
}

import { fetchSuggestions } from '../../lib/agentApi'
import { toast } from '../../lib/toast'
import { subscriptionApi } from '../../lib/subscriptionApi'
import { notifyEditorContentSaved, setOpenEditorFlush } from '../../lib/editorSaveTracker'

describe('ChatPanel mount smoke', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    sessionStorage.clear()
    mockFirstWork.get.mockReset().mockResolvedValue(inactiveFirstWork)
    // clearAllMocks keeps queued *Once values, so a lookup left over from one test cannot leak into the next.
    mockGetFile.mockReset()
    capturedUseAgentStream.options = null
    mockStreamSnapshot.items = []
    mockAgentStreamState.isStreaming = false
    mockAgentStreamState.isThinking = false
    mockAgentStreamState.thinkingContent = ''
    mockAgentStreamState.error = null
    mockAgentStreamState.errorCode = null
    mockAgentStreamState.retryable = false
    localStorage.removeItem('zenstory_suggestions_cache_project-1')
    localStorage.removeItem('zenstory_inspiration_project-1')
    localStorage.removeItem('zenstory_next_step_dismissed_project-1')
    mockQuota.value = { ai_conversations: { used: 2, limit: 10, reset_at: null } }
    mockProjectState.currentProjectId = 'project-1'
    mockProjectState.selectedItem = null
    mockProjectState.currentProject = { id: 'project-1', name: '外卖小哥看见倒计时' }
    mockDraft.draft = ''
    mockDraft.saveDraft.mockReturnValue(true)
    mockAttachments.fileIds = []
    // 进度 mock 每个用例重置，避免中途失败的用例把排队的返回值留给下一个。
    mockGetProgress.mockReset()
    mockGetProgress.mockResolvedValue([])
  })

  it.each(['project-1', null])('asks before navigation with a memory-only draft even when current project is %s', async activeProject => {
    const previousProject = mockProjectState.currentProjectId
    mockProjectState.currentProjectId = activeProject
    const originalPath = window.location.pathname
    setUnprotectedDeletedDraft('previous-project-with-memory-draft', true)
    const view = render(<BrowserRouter><Link to="/protected-draft-leave">leave-project</Link><ChatPanel /></BrowserRouter>)
    try {
      fireEvent.click(screen.getByText('leave-project'))
      expect(await screen.findByRole('dialog')).toHaveTextContent('editor:deletedFile.leaveMessage')
      expect(window.location.pathname).toBe(originalPath)
      fireEvent.click(screen.getByTestId('leave-dialog-stay'))
      expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
      expect(window.location.pathname).toBe(originalPath)
    } finally {
      act(() => setUnprotectedDeletedDraft('previous-project-with-memory-draft', false))
      view.unmount()
      mockProjectState.currentProjectId = previousProject
    }
  })

  it.each([false, true])('opens the exact file using existing selection while streaming (mobile=%s)', async isMobile => {
    mockLayout.isMobile = isMobile
    mockAgentStreamState.isStreaming = true
    mockDraft.draft = 'Keep my chat draft'
    try {
      render(<ChatPanel />)
      await waitFor(() => expect(mockMessageList).toHaveBeenCalled())
      const props = mockMessageList.mock.calls.at(-1)?.[0] as { onOpenFile?: (id: string, fileType: string, title: string) => void }
      expect(props.onOpenFile).toBeTypeOf('function')
      const previousScrolls = mockScrollToBottom.mock.calls.length
      act(() => props.onOpenFile?.('exact-file', 'script', 'My script'))
      expect(mockProjectState.setSelectedItem).toHaveBeenCalledWith({ id: 'exact-file', type: 'script', title: 'My script' })
      expect(mockLayout.switchToEditor).toHaveBeenCalledTimes(isMobile ? 1 : 0)
      expect(mockStartStream).not.toHaveBeenCalled()
      expect(mockStop).not.toHaveBeenCalled()
      expect(mockDraft.clearDraft).not.toHaveBeenCalled()
      expect(mockDraft.draft).toBe('Keep my chat draft')
      expect(mockScrollToBottom).toHaveBeenCalledTimes(previousScrolls)
    } finally { mockLayout.isMobile = false }
  })

  it('opens a receipt file whose type the receipt does not carry by the file\'s own type', async () => {
    mockGetFile.mockResolvedValueOnce({ id: 'ep-1', title: '第1集', file_type: 'script' })
    mockAgentStreamState.isStreaming = true
    render(<ChatPanel />)
    await waitFor(() => expect(mockMessageList).toHaveBeenCalled())
    const props = mockMessageList.mock.calls.at(-1)?.[0] as { onOpenFile?: (id: string, fileType: string, title: string) => void }
    act(() => props.onOpenFile?.('ep-1', '', '第1集'))
    await waitFor(() => expect(mockProjectState.setSelectedItem).toHaveBeenCalledWith({ id: 'ep-1', type: 'script', title: '第1集' }))
    expect(mockGetFile).toHaveBeenCalledWith('ep-1')

    // The lookup fails for another reason (offline): still open it the ordinary way.
    mockGetFile.mockRejectedValueOnce(new Error('offline'))
    act(() => props.onOpenFile?.('ch-1', '', '第一章'))
    await waitFor(() => expect(mockProjectState.setSelectedItem).toHaveBeenCalledWith({ id: 'ch-1', type: 'draft', title: '第一章' }))
  })

  it('opens a renamed receipt file under its current title', async () => {
    mockGetFile.mockResolvedValueOnce({ id: 'ch-1', title: '第一章 雨夜', file_type: 'draft' })
    mockAgentStreamState.isStreaming = true
    render(<ChatPanel />)
    await waitFor(() => expect(mockMessageList).toHaveBeenCalled())
    const props = mockMessageList.mock.calls.at(-1)?.[0] as { onOpenFile?: (id: string, fileType: string, title: string) => void }
    act(() => props.onOpenFile?.('ch-1', '', '第一章'))
    await waitFor(() => expect(mockProjectState.setSelectedItem).toHaveBeenCalledWith({ id: 'ch-1', type: 'draft', title: '第一章 雨夜' }))
  })

  it.each([
    [404, 'ERR_NOT_FOUND'],
    [403, 'ERR_FORBIDDEN'],
  ])('still opens a receipt file whose lookup fails with %i so the editor shows its own load error', async (status, code) => {
    const { ApiError } = await import('../../lib/apiClient')
    mockGetFile.mockRejectedValueOnce(new ApiError(status, code))
    mockAgentStreamState.isStreaming = true
    render(<ChatPanel />)
    await waitFor(() => expect(mockMessageList).toHaveBeenCalled())
    const props = mockMessageList.mock.calls.at(-1)?.[0] as { onOpenFile?: (id: string, fileType: string, title: string) => void }
    act(() => props.onOpenFile?.('ch-gone', '', '第一章'))
    await waitFor(() => expect(mockProjectState.setSelectedItem).toHaveBeenCalledWith({ id: 'ch-gone', type: 'draft', title: '第一章' }))
    expect(toast.error).not.toHaveBeenCalled()
  })

  it('does not take the selection back when the author picks another file during the lookup', async () => {
    let resolveFile: (file: { id: string; title: string; file_type: string }) => void = () => {}
    mockGetFile.mockReturnValueOnce(new Promise((resolve) => { resolveFile = resolve }))
    mockAgentStreamState.isStreaming = true
    const { rerender } = render(<ChatPanel />)
    await waitFor(() => expect(mockMessageList).toHaveBeenCalled())
    const props = mockMessageList.mock.calls.at(-1)?.[0] as { onOpenFile?: (id: string, fileType: string, title: string) => void }
    act(() => props.onOpenFile?.('ch-1', '', '第一章'))
    expect(mockGetFile).toHaveBeenCalledWith('ch-1')
    expect(mockProjectState.setSelectedItem).not.toHaveBeenCalled()

    mockProjectState.selectedItem = { id: 'other', type: 'draft', title: '别的文件' }
    rerender(nextChatPanel())
    await act(async () => { resolveFile({ id: 'ch-1', title: '第一章', file_type: 'draft' }) })
    expect(mockProjectState.setSelectedItem).not.toHaveBeenCalled()
  })

  it('keeps the existing selection object when opening the same file', async () => {
    mockAgentStreamState.isStreaming = true
    mockProjectState.selectedItem = { id: 'already-open', type: 'draft', title: 'Unsaved title' }
    render(<ChatPanel />)
    await waitFor(() => expect(mockMessageList).toHaveBeenCalled())
    const props = mockMessageList.mock.calls.at(-1)?.[0] as { onOpenFile?: (id: string, fileType: string, title: string) => void }
    act(() => props.onOpenFile?.('already-open', 'draft', 'Older server title'))
    expect(mockProjectState.setSelectedItem).not.toHaveBeenCalled()
  })

  it('preserves directory selection instead of treating it as an editable draft', async () => {
    mockAgentStreamState.isStreaming = true
    render(<ChatPanel />)
    await waitFor(() => expect(mockMessageList).toHaveBeenCalled())
    const props = mockMessageList.mock.calls.at(-1)?.[0] as { onOpenFile?: (id: string, fileType: string, title: string) => void }
    act(() => props.onOpenFile?.('folder-1', 'folder', 'Drafts'))
    expect(mockProjectState.setSelectedItem).toHaveBeenCalledWith({ id: 'folder-1', type: 'folder', title: 'Drafts' })
  })

  it('rejects an old title callback after switching projects', async () => {
    mockAgentStreamState.isStreaming = true
    const { rerender } = render(<ChatPanel />)
    await waitFor(() => expect(mockMessageList).toHaveBeenCalled())
    const props = mockMessageList.mock.calls.at(-1)?.[0] as { onOpenFile?: (id: string, fileType: string, title: string) => void }
    mockProjectState.currentProjectId = 'project-2'
    mockProjectState.currentProject = { id: 'project-2', name: 'Another project' }
    rerender(nextChatPanel())
    act(() => props.onOpenFile?.('old-file', 'draft', 'Old project file'))
    expect(mockProjectState.setSelectedItem).not.toHaveBeenCalled()
  })

  it('does not expose file opening without a confirmed current project', async () => {
    mockProjectState.currentProject = null
    mockAgentStreamState.isStreaming = true
    render(<ChatPanel />)
    await waitFor(() => expect(mockMessageList).toHaveBeenCalled())
    expect((mockMessageList.mock.calls.at(-1)?.[0] as { onOpenFile?: unknown }).onOpenFile).toBeUndefined()
  })

  it('opens Writing Conventions when a remembered-note card asks to edit memory', async () => {
    withEarlierTurn()
    render(<ChatPanel />)
    await waitFor(() => expect(mockMessageList).toHaveBeenCalled())

    const props = mockMessageList.mock.calls.at(-1)?.[0] as { onOpenAIMemory?: () => void }
    act(() => props.onOpenAIMemory?.())

    expect(await screen.findByTestId('mock-project-status-dialog')).toHaveAttribute('data-initial-section', 'writing-agreements')
    expect(mockProjectStatusDialog.mock.calls.at(-1)?.[0]).toMatchObject({ initialSection: 'writing-agreements' })
  })

  it('opens AI Memory from the header without forcing a field section', async () => {
    render(<ChatPanel />)

    fireEvent.click(screen.getByRole('button', { name: 'chat:panel.aiMemory' }))

    expect(await screen.findByTestId('mock-project-status-dialog')).toHaveAttribute('data-initial-section', '')
    expect(mockProjectStatusDialog.mock.calls.at(-1)?.[0]).toMatchObject({ initialSection: undefined })
  })

  it('mounts without runtime initialization errors', async () => {
    expect(() => render(<ChatPanel />)).not.toThrow()

    await waitFor(() => {
      expect(screen.getByTestId('message-list')).toBeInTheDocument()
    })

    expect(screen.getByTestId('mock-message-input')).toBeInTheDocument()
  })

  it('hydrates historical tool cards and status cards into message list', async () => {
    vi.mocked(getRecentMessages).mockResolvedValueOnce([
      {
        id: 'msg-1',
        session_id: 'session-1',
        role: 'assistant',
        content: '仅正文保留',
        tool_calls: '[{"id":"tool-1","name":"query_files","arguments":"{}","status":"success","result":{"items":[]}}]',
        created_at: '2026-03-01T12:00:00Z',
        metadata: '{"status_cards":[{"type":"workflow_stopped","reason":"clarification_needed","question":"请确认主角姓名"}]}',
      },
    ] as never)

    render(<ChatPanel />)

    await waitFor(() => {
      expect(mockMessageList).toHaveBeenCalled()
    })

    const calls = mockMessageList.mock.calls;
    const lastProps = calls[calls.length - 1]?.[0] as {
      messages?: Array<{
        toolCalls?: unknown[];
        toolResults?: unknown[];
        statusCards?: unknown[];
        content: string;
      }>;
    };
    expect(lastProps.messages?.[0]?.content).toBe('仅正文保留')
    expect(lastProps.messages?.[0]?.toolCalls).toEqual([])
    expect(lastProps.messages?.[0]?.toolResults).toHaveLength(1)
    expect(lastProps.messages?.[0]?.statusCards).toHaveLength(1)
  })

  it('hydrates ordered metadata using final tool results rather than grouping categories', async () => {
    vi.mocked(getRecentMessages).mockResolvedValueOnce([{
      id: 'ordered-backend', session_id: 'session-1', role: 'assistant', content: 'BeforeAfter',
      tool_calls: JSON.stringify([{ id: 'tool-1', name: 'query_files', arguments: {}, status: 'success', result: { items: [] } }]),
      metadata: JSON.stringify({ display_events: [
        { type: 'content', content: 'Before' }, { type: 'tool_call', tool_call_index: 0 },
        { type: 'content', content: 'After' }, { type: 'agent_selected', data: { agent_type: 'writer', agent_name: 'Writer' } },
      ] }), created_at: '2026-10-05T10:00:00Z',
    }] as never)
    render(<ChatPanel />)
    await waitFor(() => {
      const props = mockMessageList.mock.calls.at(-1)?.[0] as { messages?: Array<{ displayItems?: Array<{ type: string; toolCalls?: Array<{ status: string }> }> }> }
      expect(props.messages?.[0]?.displayItems?.map(item => item.type)).toEqual(['content', 'tool_calls', 'content', 'agent_selected'])
      expect(props.messages?.[0]?.displayItems?.[1].toolCalls?.[0].status).toBe('success')
    })
  })

  it('preserves the synchronous stream buffer on completion including handoff events', async () => {
    const timestamp = new Date()
    mockStreamSnapshot.items = [
      { type: 'content', id: 'before', content: 'Before', timestamp },
      { type: 'thinking_status', id: 'handoff', content: 'Handing off', timestamp },
      { type: 'content', id: 'after', content: 'After', timestamp },
    ]
    render(<ChatPanel />)
    await waitFor(() => expect(capturedUseAgentStream.options).not.toBeNull())
    await act(async () => {
      const options = capturedUseAgentStream.options as { onComplete: (segments: unknown[]) => Promise<void> }
      await options.onComplete([{ type: 'content', id: 'before', content: 'Before' }, { type: 'content', id: 'after', content: 'After' }])
    })
    await waitFor(() => {
      const props = mockMessageList.mock.calls.at(-1)?.[0] as { messages?: Array<{ displayItems?: unknown[] }> }
      expect(props.messages?.at(-1)?.displayItems).toEqual(mockStreamSnapshot.items)
    })
    await waitFor(() => expect(vi.mocked(getRecentMessages).mock.calls.length).toBeGreaterThanOrEqual(2))
    expect(vi.mocked(getRecentMessages).mock.calls.at(-1)).toEqual(['project-1', 50])
  })

  it('a finished reply drops 正在组装上下文 / 正在思考 but keeps the handoff line and text', async () => {
    const timestamp = new Date()
    mockStreamSnapshot.items = [
      { type: 'thinking_status', id: 'ctx', content: '正在组装上下文...', transient: true, timestamp },
      { type: 'thinking_status', id: 'think', content: "正在思考…", transient: true, timestamp },
      { type: 'thinking_status', id: 'handoff', content: '接下来由内容创作者继续', timestamp },
      { type: 'content', id: 'reply', content: '大纲写好了', timestamp },
    ]
    render(<ChatPanel />)
    await waitFor(() => expect(capturedUseAgentStream.options).not.toBeNull())
    await act(async () => {
      await roundOptions().onComplete([{ type: 'content', id: 'reply', content: '大纲写好了' }])
    })
    await waitFor(() => {
      const props = mockMessageList.mock.calls.at(-1)?.[0] as { messages?: Array<{ displayItems?: Array<{ id: string }> }> }
      expect(props.messages?.at(-1)?.displayItems?.map((item) => item.id)).toEqual(['handoff', 'reply'])
    })
  })

  it('a confirmed refund puts the cached count back to the pre-round value at once, then refetches', async () => {
    const quotaKey = ['subscription-quota', 'test-user']
    const cachedUsed = () =>
      testQueryClient.getQueryData<{ ai_conversations: { used: number } }>(quotaKey)?.ai_conversations.used
    mockQuota.value = { ai_conversations: { used: 1, limit: 10, reset_at: null } }
    render(<ChatPanel />)
    await waitFor(() => expect(cachedUsed()).toBe(1))
    await waitFor(() => expect(lastMessageInputProps()?.onSend).toBeTypeOf('function'))
    await act(async () => { await lastMessageInputProps().onSend('写第一章', []) })

    // 服务端开轮时预扣：这一轮进行中徽标是 2/10。
    mockQuota.value = { ai_conversations: { used: 2, limit: 10, reset_at: null } }
    act(() => (capturedUseAgentStream.options as { onSessionStarted: (id: string) => void }).onSessionStarted('session-1'))
    await waitFor(() => expect(cachedUsed()).toBe(2))

    // 退还后的重拉要几百毫秒到几秒才回来；这段时间里说明已写「不计入」，徽标不能还停在 2/10。
    const pending: Array<(value: unknown) => void> = []
    vi.mocked(subscriptionApi.getQuota).mockImplementation(
      () => new Promise((resolve) => { pending.push(resolve) }) as never,
    )
    try {
      const callsBefore = vi.mocked(subscriptionApi.getQuota).mock.calls.length
      act(() => roundOptions().onQuotaRefunded('stopped'))
      expect(cachedUsed()).toBe(1)
      // 同一轮重复的退还帧不会再减一次。
      act(() => roundOptions().onQuotaRefunded('stopped'))
      expect(cachedUsed()).toBe(1)
      // 仍然去拉真值（别的设备同时用了额度时由它纠正）。
      await waitFor(() => expect(vi.mocked(subscriptionApi.getQuota).mock.calls.length).toBeGreaterThan(callsBefore))
      await act(async () => {
        pending.forEach((resolve) => resolve({ ai_conversations: { used: 1, limit: 10, reset_at: null } }))
      })
      await waitFor(() => expect(cachedUsed()).toBe(1))
    } finally {
      vi.mocked(subscriptionApi.getQuota).mockImplementation(async () => mockQuota.value as never)
    }
  })

  it('assigns backendMessageId for status-only completions using done metadata', async () => {
    vi.mocked(getRecentMessages)
      .mockResolvedValueOnce([])
      .mockResolvedValueOnce([
        {
          id: 'assistant-other',
          session_id: 'session-1',
          role: 'assistant',
          content: '旧服务可能仍返回附近消息',
          tool_calls: null,
          created_at: '2026-03-01T12:00:04Z',
          metadata: null,
        },
        {
          id: 'assistant-backend-1',
          session_id: 'session-1',
          role: 'assistant',
          content: '',
          tool_calls: null,
          created_at: '2026-03-01T12:00:05Z',
          metadata: '{"status_cards":[{"type":"workflow_stopped","reason":"clarification_needed","question":"请确认设定"}]}',
        },
      ] as never)

    render(<ChatPanel />)

    await waitFor(() => {
      expect(capturedUseAgentStream.options).not.toBeNull()
    })

    const options = capturedUseAgentStream.options as {
      onWorkflowStopped?: (data: Record<string, unknown>) => void;
      onComplete?: (segments: unknown[], meta?: Record<string, unknown>) => void;
    }

    act(() => {
      options.onWorkflowStopped?.({
        reason: 'clarification_needed',
        question: '请确认设定',
      })
    })

    await act(async () => {
      options.onComplete?.([], {
        assistantMessageId: 'assistant-backend-1',
        sessionId: 'session-1',
      })
    })

    await waitFor(() => {
      expect(vi.mocked(getRecentMessages)).toHaveBeenLastCalledWith(
        'project-1',
        50,
        undefined,
        'assistant-backend-1',
      )
      const calls = mockMessageList.mock.calls
      const lastProps = calls[calls.length - 1]?.[0] as {
        messages?: Array<{ backendMessageId?: string; statusCards?: unknown[] }>
      }
      expect(lastProps.messages?.[0]?.backendMessageId).toBe('assistant-backend-1')
      expect(lastProps.messages?.[0]?.statusCards).toHaveLength(1)
    })
  })

  it('skips post-turn getRecentMessages hydration when SSE done already provides assistantMessageId and createdAt', async () => {
    render(<ChatPanel />)

    await waitFor(() => {
      expect(vi.mocked(getRecentMessages)).toHaveBeenCalledTimes(1)
      expect(capturedUseAgentStream.options).not.toBeNull()
    })

    const options = capturedUseAgentStream.options as {
      onComplete?: (
        segments: Array<{ id: string; type: 'content'; content: string }>,
        meta?: { assistantMessageId?: string; createdAt?: string; sessionId?: string },
      ) => void
    }

    await act(async () => {
      options.onComplete?.(
        [{ id: 'seg-1', type: 'content', content: '直接完成的回复' }],
        {
          assistantMessageId: 'assistant-direct-1',
          createdAt: '2026-12-06T03:05:00Z',
          sessionId: 'session-1',
        },
      )
    })

    await waitFor(() => {
      const calls = mockMessageList.mock.calls
      const lastProps = calls[calls.length - 1]?.[0] as {
        messages?: Array<{ backendMessageId?: string; timestamp?: Date; content?: string }>
      }
      const msg = lastProps.messages?.find((m) => m.backendMessageId === 'assistant-direct-1')
      expect(msg).toBeDefined()
      expect(msg?.timestamp?.toISOString()).toBe('2026-12-06T03:05:00.000Z')
    })

    // Only the initial mount history load happened — no redundant post-turn hydration call.
    expect(vi.mocked(getRecentMessages)).toHaveBeenCalledTimes(1)
  })

  it('names the file getting its text in the waiting line, through a refused step and the correction rerun', async () => {
    mockAgentStreamState.isStreaming = true
    render(<ChatPanel />)
    await waitFor(() => expect(capturedUseAgentStream.options).not.toBeNull())
    const options = capturedUseAgentStream.options as {
      onStart?: () => void;
      onToolResult?: (toolName: string, status: string, result?: Record<string, unknown>, error?: string) => void;
      onFileContent?: (fileId: string, chunk: string) => void;
      onFileContentEnd?: (fileId: string) => void;
    }
    act(() => {
      options.onStart?.()
      options.onToolResult?.('create_file', 'success', { data: { id: 'ch-1', title: '第一章', file_type: 'draft', content: '', awaiting_body: true } })
      options.onToolResult?.('edit_file', 'error', { status: 'error', error_type: 'file_body_pending' }, 'internal')
      options.onFileContentEnd?.('ch-1')
    })
    await waitFor(() => expect(screen.getByTestId('stream-activity-line')).toHaveTextContent('chat:activity.preparingBody'), { timeout: 2500 })

    act(() => {
      options.onFileContent?.('ch-1', '林舟推开门。')
    })
    await waitFor(() => expect(screen.getByTestId('stream-activity-line')).toHaveTextContent('chat:activity.writingBodyWords'), { timeout: 2500 })
    expect(streamCallbacks.onFileContentEnd).toHaveBeenCalledWith('ch-1')
  })

  it('keeps the time-limit reason on a live pause card and its saved status card', async () => {
    render(<ChatPanel />)
    await waitFor(() => expect(capturedUseAgentStream.options).not.toBeNull())

    const options = capturedUseAgentStream.options as {
      onIterationExhausted?: (...args: unknown[]) => void;
      onComplete?: (segments: unknown[], meta?: Record<string, unknown>) => void;
    }
    act(() => {
      options.onIterationExhausted?.('tool_call', 30, 120, 'internal reason', 'writer', 'wall_clock')
    })
    expect(streamCallbacks.onIterationExhausted).toHaveBeenCalledWith('tool_call', 30, 120, 'internal reason', 'writer', 'wall_clock')

    await act(async () => {
      options.onComplete?.([], { assistantMessageId: 'assistant-time', sessionId: 'session-1' })
    })
    await waitFor(() => {
      const calls = mockMessageList.mock.calls
      const lastProps = calls[calls.length - 1]?.[0] as { messages?: Array<{ statusCards?: Array<{ limit?: string }> }> }
      expect(lastProps.messages?.[0]?.statusCards?.[0]?.limit).toBe('wall_clock')
    })
  })

  it('forwards mutation and partial completion metadata to snapshot finalization', async () => {
    render(<ChatPanel />)
    await waitFor(() => expect(capturedUseAgentStream.options).not.toBeNull())

    const options = capturedUseAgentStream.options as {
      onComplete?: (segments: unknown[], meta?: Record<string, unknown>) => void;
    }
    await act(async () => {
      options.onComplete?.([], {
        confirmedFileMutation: false,
        partial: true,
      })
    })

    expect(streamCallbacks.onComplete).toHaveBeenCalledWith([], {
      confirmedFileMutation: false,
      partial: true,
    })
  })

  it('offers the same upgrade path when the daily cost backstop trips, without revealing a second quota', async () => {
    const originalLocation = window.location
    const assignMock = vi.fn()
    Object.defineProperty(window, 'location', {
      value: { ...originalLocation, assign: assignMock },
      writable: true,
      configurable: true,
    })

    try {
      mockAgentStreamState.errorCode = 'ERR_QUOTA_AI_DAILY_COST_EXCEEDED'
      mockAgentStreamState.error = '今日 AI 额度已用完'
      // The cached count still shows room (2/10) and the framework is ready for chapter 1.
      mockGetProgress.mockResolvedValue([
        { project_id: 'project-1', written_units: 0, word_count: 0, framework_ready: true },
      ])
      render(<ChatPanel />)
      // 成本兜底和每日条数用同一个标题与说明；错误码文案本身不再重复显示。
      const card = await screen.findByTestId('chat-quota-card')
      await waitFor(() => expect(card).toHaveTextContent('今天的免费 AI 消息用完了'))
      expect(card).toHaveTextContent(/北京时间明天 00:00 恢复/)
      // No count it cannot back up (the badge says 2/10), and no second limit.
      expect(card).not.toHaveTextContent(/\d+ 条/)
      expect(screen.queryByText('今日 AI 额度已用完')).not.toBeInTheDocument()
      // Treated like the used-up day: no chapter-1 offer, and Send explains instead of sending.
      await waitFor(() => expect(mockGetProgress).toHaveBeenCalled())
      await act(async () => {})
      expect(screen.queryByTestId('next-step-card')).not.toBeInTheDocument()
      expect(lastMessageInputProps().onBlockedSend).toBeTypeOf('function')
      expect(lastMessageInputProps().placeholder).toBe('可先记下灵感，留在这里稍后发送…')
      await act(async () => { await lastMessageInputProps().onSend('按大纲写第一章正文', []) })
      expect(mockStartStream).not.toHaveBeenCalled()
      expect(mockDraft.saveDraft).toHaveBeenCalledWith('按大纲写第一章正文')

      within(card).getByRole('button', { name: '升级专业版' }).click()
      expect(assignMock).toHaveBeenCalledWith('/dashboard/billing?source=chat_quota_blocked')
    } finally {
      mockGetProgress.mockResolvedValue([])
      Object.defineProperty(window, 'location', {
        value: originalLocation,
        writable: true,
        configurable: true,
      })
    }
  })

  it('does not tell the author to reply 继续 when a round times out on the last AI message of the day', async () => {
    mockQuota.value = { ai_conversations: { used: 3, limit: 3, reset_at: null } }
    mockAgentStreamState.errorCode = 'ERR_AGENT_RUN_TIMEOUT'
    mockAgentStreamState.error = '这一轮写得太久，先停下了。回复「继续」就能接着写。'
    mockAgentStreamState.retryable = true
    withEarlierTurn()
    render(<ChatPanel />)
    expect(await screen.findByTestId('chat-quota-card')).toBeInTheDocument()
    const alert = screen.getByRole('alert')
    expect(alert).toHaveTextContent('chat:panel.streamErrorTitle')
    expect(alert).toHaveTextContent('chat:panel.streamErrorQuotaPaused')
    expect(alert).not.toHaveTextContent('继续')
    expect(within(alert).queryByRole('button')).not.toBeInTheDocument()
    // Pause cards in the list stop offering 继续完成 too.
    expect(mockMessageList.mock.calls.at(-1)?.[0]).toMatchObject({ nextStepsBlocked: true })
  })

  it('keeps the 继续 hint on a timed-out round while today still has AI messages', async () => {
    mockAgentStreamState.errorCode = 'ERR_AGENT_RUN_TIMEOUT'
    mockAgentStreamState.error = '这一轮写得太久，先停下了。回复「继续」就能接着写。'
    withEarlierTurn()
    render(<ChatPanel />)
    const alert = await screen.findByRole('alert')
    expect(alert).toHaveTextContent('回复「继续」就能接着写')
    expect(screen.queryByTestId('chat-quota-card')).not.toBeInTheDocument()
    expect(mockMessageList.mock.calls.at(-1)?.[0]).toMatchObject({ nextStepsBlocked: false })
  })

  it('clears the quota error at Beijing midnight so yesterday\'s card does not come back', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    try {
      // 23:59:58 Beijing time.
      vi.setSystemTime(new Date('2026-10-09T15:59:58Z'))
      mockAgentStreamState.errorCode = 'ERR_QUOTA_AI_DAILY_COST_EXCEEDED'
      mockAgentStreamState.error = 'cost backstop'
      render(<ChatPanel />)
      expect(await screen.findByTestId('chat-quota-card')).toBeInTheDocument()
      expect(mockClearError).not.toHaveBeenCalled()
      await act(async () => {
        vi.advanceTimersByTime(3000)
      })
      expect(mockClearError).toHaveBeenCalledTimes(1)
    } finally {
      vi.useRealTimers()
    }
  })

  it('reports a send held back by the used-up day, and a send the server refused for it', async () => {
    mockQuota.value = { ai_conversations: { used: 3, limit: 3, reset_at: null } }
    render(<ChatPanel />)
    await waitFor(() => expect(lastMessageInputProps().onBlockedSend).toBeTypeOf('function'))
    expect(mockReportActivationEvent).not.toHaveBeenCalled()

    await act(async () => { await lastMessageInputProps().onSend('按大纲写第一章正文', []) })
    expect(mockStartStream).not.toHaveBeenCalled()
    expect(mockReportActivationEvent).toHaveBeenLastCalledWith('test-user', {
      event_name: 'ai_send_blocked_quota',
      surface: 'chat',
      project_id: 'project-1',
      server_refused: false,
      is_mobile: false,
    })

    const options = capturedUseAgentStream.options as { onError: (message: string, code?: string, retryable?: boolean) => void }
    act(() => { options.onError('quota exceeded', 'ERR_QUOTA_AI_CONVERSATIONS_EXCEEDED', false) })
    expect(mockReportActivationEvent).toHaveBeenLastCalledWith('test-user', expect.objectContaining({
      event_name: 'ai_send_blocked_quota',
      server_refused: true,
    }))
  })

  it('opens quota upgrade modal when quota error code is returned', async () => {
    mockAgentStreamState.errorCode = 'ERR_QUOTA_AI_CONVERSATIONS_EXCEEDED'
    mockAgentStreamState.error = 'quota exceeded'

    render(<ChatPanel />)

    await waitFor(() => {
      expect(screen.getAllByText('今天的免费 AI 消息用完了').length).toBeGreaterThan(0)
    })
    // 同一件事不在一张卡片里说三遍：额度错误不再渲染原始 {error}。
    expect(screen.queryByText('quota exceeded')).not.toBeInTheDocument()
  })

  it('tells the author a round was not charged only after the backend confirms the refund', async () => {
    vi.mocked(getRecentMessages).mockResolvedValueOnce([{
      id: 'user-1', session_id: 'session-1', role: 'user', content: '写第五章',
      created_at: '2026-10-05T10:00:00Z',
    }] as never)
    render(<ChatPanel />)
    await waitFor(() => expect(screen.getByTestId('mock-message-list')).toBeInTheDocument())
    expect(screen.queryByTestId('chat-quota-refund-note')).not.toBeInTheDocument()

    const options = () => capturedUseAgentStream.options as {
      onQuotaRefunded: (kind: 'no_progress' | 'no_change' | 'error') => void
      onStart: () => void
    }
    act(() => options().onQuotaRefunded('no_progress'))
    expect(await screen.findByText('这一轮没有改动文件，不计入今日 AI 消息。')).toBeInTheDocument()

    act(() => options().onQuotaRefunded('no_change'))
    expect(await screen.findByText('这一轮没有改动文件，不计入今日 AI 消息。')).toBeInTheDocument()

    act(() => options().onQuotaRefunded('error'))
    expect(await screen.findByText('这次出错不计入今日 AI 消息。')).toBeInTheDocument()

    // 下一轮开始就清掉，不把上一轮的说明带过去。
    act(() => options().onStart())
    await waitFor(() => expect(screen.queryByTestId('chat-quota-refund-note')).not.toBeInTheDocument())
  })

  it('consumes pendingAgentUiAction for natural_polish with structured ui_action and does not leak it to the next message', async () => {
    mockProjectState.consumeAgentUiAction.mockImplementation((id: number) => {
      if (mockProjectState.pendingAgentUiAction?.id === id) {
        mockProjectState.pendingAgentUiAction = null
      }
    })
    try {
      const { rerender } = render(<ChatPanel />)
      await waitFor(() => expect(screen.getByTestId('mock-message-input')).toBeInTheDocument())
      await waitFor(() => expect(lastMessageInputProps()?.onSend).toBeTypeOf('function'))

      mockProjectState.pendingAgentUiAction = {
        id: 7,
        projectId: 'project-1',
        action: 'natural_polish',
        fileId: 'file-ch1',
        fileType: 'draft',
        fileTitle: '第一章',
        selectedText: '他心头一紧。',
      }
      rerender(nextChatPanel())

      await waitFor(() => expect(mockStartStream).toHaveBeenCalledTimes(1))
      expect(mockProjectState.consumeAgentUiAction).toHaveBeenCalledWith(7)
      expect(mockStartStream).toHaveBeenLastCalledWith(expect.objectContaining({
        ui_action: 'natural_polish',
        selected_text: '他心头一紧。',
        metadata: expect.objectContaining({
          current_file_id: 'file-ch1',
          current_file_type: 'draft',
          current_file_title: '第一章',
          entry: 'editor_natural_polish',
        }),
      }))

      // Wait for startRound's same-tick double-click lock to release, then send a normal follow-up message: ui_action must NOT leak.
      await act(async () => {
        await new Promise((resolve) => setTimeout(resolve, 0))
      })
      rerender(nextChatPanel())
      await act(async () => { await lastMessageInputProps().onSend('第二段再收紧一点') })
      await waitFor(() => expect(mockStartStream).toHaveBeenCalledTimes(2))
      const secondCall = mockStartStream.mock.calls[1][0] as { ui_action?: string; message: string }
      expect(secondCall.message).toBe('第二段再收紧一点')
      expect(secondCall.ui_action).toBeUndefined()
    } finally {
      mockProjectState.pendingAgentUiAction = null
      mockProjectState.consumeAgentUiAction.mockReset()
    }
  })

  type RoundOptions = {
    onQuotaRefunded: (kind: 'no_progress' | 'error' | 'stopped', removedFiles?: Array<{ id: string; title: string }>) => void
    onComplete: (segments: unknown[], meta?: Record<string, unknown>) => Promise<void>
  }
  const roundOptions = () => capturedUseAgentStream.options as unknown as RoundOptions
  const userBubbles = () =>
    ((mockMessageList.mock.calls.at(-1)?.[0] as { messages?: Array<{ role: string; content: string }> })?.messages ?? [])
      .filter((message) => message.role === 'user')

  it('after a stop that wrote nothing, resends the same round with its skills and attachments', async () => {
    mockAttachments.fileIds = ['file-outline']
    render(<ChatPanel />)
    await waitFor(() => expect(lastMessageInputProps()?.onSend).toBeTypeOf('function'))

    await act(async () => { await lastMessageInputProps().onSend('写第五章', ['skill-suspense']) })
    act(() => roundOptions().onQuotaRefunded('stopped'))
    expect(await screen.findByText(/已停止，AI 还没开始生成，不计入今日 AI 消息/)).toBeInTheDocument()

    fireEvent.click(screen.getByTestId('chat-resend-after-stop'))
    await waitFor(() => expect(mockStartStream).toHaveBeenCalledTimes(2))
    const [original, resent] = mockStartStream.mock.calls.map((call) => call[0]) as Array<{
      message: string
      selected_skill_ids?: string[]
      metadata: Record<string, unknown>
    }>
    expect(resent.message).toBe('写第五章')
    expect(resent.selected_skill_ids).toEqual(['skill-suspense'])
    expect(resent.metadata.attached_file_ids).toEqual(['file-outline'])
    expect(resent.metadata).toEqual({ ...original.metadata, resent_after_stop: true })
    await waitFor(() => expect(userBubbles().map((m) => m.content)).toEqual(['写第五章', '写第五章']))
  })

  it('starts one round, with one bubble, when 重新发送 is pressed twice in the same tick', async () => {
    render(<ChatPanel />)
    await waitFor(() => expect(lastMessageInputProps()?.onSend).toBeTypeOf('function'))
    await act(async () => { await lastMessageInputProps().onSend('写第五章', []) })
    await act(async () => { await new Promise((resolve) => setTimeout(resolve, 0)) })
    act(() => roundOptions().onQuotaRefunded('stopped'))
    const resend = await screen.findByTestId('chat-resend-after-stop')

    act(() => {
      resend.click()
      resend.click()
    })

    expect(mockStartStream).toHaveBeenCalledTimes(2)
    await waitFor(() => expect(userBubbles()).toHaveLength(2))
  })

  it('quietly cleans up blank files after a refunded stop and refreshes the file tree', async () => {
    render(<ChatPanel />)
    await waitFor(() => expect(lastMessageInputProps()?.onSend).toBeTypeOf('function'))
    await act(async () => { await lastMessageInputProps().onSend('写第一章', []) })

    act(() => roundOptions().onQuotaRefunded('stopped', [{ id: 'ch-1', title: '第1章 最后一页' }]))

    const note = await screen.findByTestId('chat-quota-refund-note')
    expect(note).toHaveTextContent('已停止，AI 还没开始生成，不计入今日 AI 消息。')
    expect(note).not.toHaveTextContent('第1章 最后一页')
    expect(mockProjectState.triggerFileTreeRefresh).toHaveBeenCalled()
  })

  it('asks for no suggestions after a stop that wrote nothing', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    try {
      render(<ChatPanel />)
      await waitFor(() => expect(capturedUseAgentStream.options).not.toBeNull())
      await act(async () => {
        vi.advanceTimersByTime(20000)
      })
      const suggestionRequests = vi.mocked(fetchSuggestions).mock.calls.length
      mockStreamSnapshot.items = [
        { type: 'workflow_stopped', id: 'stop', reason: 'user_stopped', timestamp: new Date() },
      ]
      await act(async () => {
        await roundOptions().onComplete([], {
          stoppedByAuthor: true,
          producedOutput: false,
          assistantMessageId: 'assistant-stopped',
        })
      })
      await act(async () => {
        vi.advanceTimersByTime(20000)
      })
      expect(vi.mocked(fetchSuggestions).mock.calls.length).toBe(suggestionRequests)
    } finally {
      vi.useRealTimers()
    }
  })

  it('binds a stopped round only by its own id and never guesses an older message', async () => {
    vi.mocked(getRecentMessages).mockResolvedValue([
      // An older stopped round that is still "unassigned" in the panel.
      { id: 'older-stopped', session_id: 's', role: 'assistant', content: '', created_at: '2026-10-09T05:29:41Z' },
    ] as never)
    render(<ChatPanel />)
    await waitFor(() => expect(capturedUseAgentStream.options).not.toBeNull())
    const historyLoads = vi.mocked(getRecentMessages).mock.calls.length
    mockStreamSnapshot.items = [{ type: 'content', id: 'c', content: '第一段', timestamp: new Date() }]

    // The stop fell back to dropping the connection: no id arrived.
    await act(async () => {
      await roundOptions().onComplete([{ type: 'content', id: 'c', content: '第一段' }], { partial: true })
    })

    const last = (mockMessageList.mock.calls.at(-1)?.[0] as {
      messages: Array<{ backendMessageId?: string; feedbackUnavailable?: boolean }>
    }).messages.at(-1)
    expect(last?.backendMessageId).toBeUndefined()
    // No "消息还在保存" forever: feedback is simply not offered for this bubble.
    expect(last?.feedbackUnavailable).toBe(true)
    expect(vi.mocked(getRecentMessages).mock.calls.length).toBe(historyLoads)
    vi.mocked(getRecentMessages).mockResolvedValue([] as never)
  })

  it('leaves no empty 「正在组装上下文…」 bubble when the first round fails', async () => {
    render(<ChatPanel />)
    await waitFor(() => expect(capturedUseAgentStream.options).not.toBeNull())
    await act(async () => { await lastMessageInputProps().onSend('写一个短篇', []) })
    mockStreamSnapshot.items = [{ type: 'thinking_status', id: 't', content: '正在组装上下文...', timestamp: new Date() }]

    await act(async () => {
      await roundOptions().onComplete([], { partial: true })
    })

    const messages = (mockMessageList.mock.calls.at(-1)?.[0] as { messages: Array<{ role: string }> }).messages
    expect(messages.map((m) => m.role)).toEqual(['user'])
  })

  it('shows how a stopped round ended after the history is reloaded', async () => {
    vi.mocked(getRecentMessages).mockResolvedValueOnce([
      { id: 'u', session_id: 's', role: 'user', content: '写第一章', created_at: '2026-10-09T05:29:00Z' },
      {
        id: 'a', session_id: 's', role: 'assistant', content: '', created_at: '2026-10-09T05:29:41Z',
        metadata: JSON.stringify({
          stop_reason: 'user_stopped',
          stop_outcome: { reason: 'user_stopped', charged: false, saved_output: false, removed_files: ['第1章'] },
        }),
      },
    ] as never)
    render(<ChatPanel />)

    await waitFor(() => {
      const props = mockMessageList.mock.calls.at(-1)?.[0] as {
        messages?: Array<{ stopOutcome?: unknown }>
        showDailyCount?: boolean
      }
      expect(props.messages?.[1]?.stopOutcome).toEqual({
        reason: 'user_stopped', charged: false, savedOutput: false, removedFiles: ['第1章'], writtenFiles: [],
      })
      expect(props.showDailyCount).toBe(true)
    })
  })

  it('does not mention today\'s count on round-end notes while the quota is still loading', async () => {
    vi.mocked(subscriptionApi.getQuota).mockReturnValueOnce(new Promise(() => {}))
    vi.mocked(getRecentMessages).mockResolvedValueOnce([
      { id: 'u', session_id: 's', role: 'user', content: '写第一章', created_at: '2026-10-09T05:29:00Z' },
    ] as never)
    render(<ChatPanel />)
    await waitFor(() => expect(screen.getByTestId('mock-message-list')).toBeInTheDocument())
    const props = mockMessageList.mock.calls.at(-1)?.[0] as { showDailyCount?: boolean }
    expect(props.showDailyCount).toBe(false)
  })

  it('offers to resend a message that never got a reply, reusing it instead of adding another', async () => {
    vi.mocked(getRecentMessages).mockResolvedValueOnce([
      { id: 'u', session_id: 's', role: 'user', content: '写一个短篇', created_at: '2026-10-09T04:52:00Z' },
    ] as never)
    render(<ChatPanel />)

    expect(await screen.findByTestId('chat-unanswered-note')).toHaveTextContent('这条消息没有收到回复。')
    fireEvent.click(screen.getByTestId('chat-retry-unanswered'))

    await waitFor(() => expect(mockStartStream).toHaveBeenCalledTimes(1))
    const request = mockStartStream.mock.calls[0][0] as { message: string; metadata: Record<string, unknown> }
    expect(request.message).toBe('写一个短篇')
    expect(request.metadata.retry_unanswered).toBe(true)
    expect(request.metadata).not.toHaveProperty('generation_mode')
    // Still the work's first message: the retry keeps the server's first-message hint.
    expect(request.metadata.entry).toBe('first_message')
    expect(userBubbles()).toHaveLength(1)
  })

  it('resends an unanswered message after an earlier reply without the first-message hint', async () => {
    vi.mocked(getRecentMessages).mockResolvedValueOnce([
      { id: 'a', session_id: 's', role: 'assistant', content: '上一轮的回复', created_at: '2026-10-09T04:50:00Z' },
      { id: 'u', session_id: 's', role: 'user', content: '接着写', created_at: '2026-10-09T04:52:00Z' },
    ] as never)
    render(<ChatPanel />)

    fireEvent.click(await screen.findByTestId('chat-retry-unanswered'))

    await waitFor(() => expect(mockStartStream).toHaveBeenCalledTimes(1))
    const request = mockStartStream.mock.calls[0][0] as { metadata: Record<string, unknown> }
    expect(request.metadata.retry_unanswered).toBe(true)
    expect(request.metadata).not.toHaveProperty('entry')
  })

  it.each(['no_progress', 'error'] as const)('offers no resend for a %s refund', async (kind) => {
    vi.mocked(getRecentMessages).mockResolvedValueOnce([{
      id: 'user-1', session_id: 'session-1', role: 'user', content: '写第五章',
      created_at: '2026-10-05T10:00:00Z',
    }] as never)
    render(<ChatPanel />)
    await waitFor(() => expect(screen.getByTestId('mock-message-list')).toBeInTheDocument())
    const options = () => capturedUseAgentStream.options as {
      onQuotaRefunded: (kind: 'no_progress' | 'error' | 'stopped') => void
    }
    act(() => options().onQuotaRefunded(kind))
    expect(await screen.findByTestId('chat-quota-refund-note')).toBeInTheDocument()
    expect(screen.queryByTestId('chat-resend-after-stop')).not.toBeInTheDocument()
  })

  it('offers to write chapter 1 once the framework exists, sending it in one press', async () => {
    mockGetProgress.mockResolvedValue([
      { project_id: 'project-1', written_units: 0, word_count: 0, framework_ready: true },
    ])
    render(<ChatPanel />)

    fireEvent.click(await screen.findByTestId('next-step-start'))

    await waitFor(() => expect(mockStartStream).toHaveBeenCalledTimes(1))
    const request = mockStartStream.mock.calls[0][0] as { message: string; metadata: Record<string, unknown> }
    expect(request.message).toBe('按大纲写第一章正文')
    expect(request.metadata.entry).toBe('next_step')
    expect(request.metadata).not.toHaveProperty('generation_mode')
    expect(screen.queryByTestId('next-step-card')).not.toBeInTheDocument()
    mockGetProgress.mockResolvedValue([])
  })

  it('keeps partial files and retry available without claiming the framework is ready during a stream error', async () => {
    // One completed character sheet makes framework_ready true even if the
    // interrupted round left its second character file empty.
    mockGetProgress.mockResolvedValue([
      { project_id: 'project-1', written_units: 0, word_count: 0, framework_ready: true },
    ])
    render(<ChatPanel />)
    await screen.findByTestId('next-step-card')
    await act(async () => { await lastMessageInputProps().onSend('补齐两个角色小传', []) })
    const toolCalls = [
      { id: 'created-1', name: 'create_file', status: 'success', result: { status: 'success', data: { id: 'filled', title: '林舟', file_type: 'character', content: '林舟的角色小传。' } } },
      { id: 'created-2', name: 'create_file', status: 'success', result: { status: 'success', data: { id: 'empty', title: '周念', file_type: 'character', content: '' } } },
    ]
    mockAgentStreamState.error = '上游模型超时，本轮生成已中断。'
    mockAgentStreamState.retryable = true
    await act(async () => {
      await roundOptions().onComplete([{ id: 'files', type: 'tool_calls', toolCalls }], { partial: true })
    })

    expect(screen.getByText('上游模型超时，本轮生成已中断。')).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'common:retry' })).toBeInTheDocument()
    expect(screen.queryByTestId('next-step-card')).not.toBeInTheDocument()
    expect(lastMessageInputProps().sendDisabled).toBe(false)
    const props = mockMessageList.mock.calls.at(-1)?.[0] as {
      messages: Array<{ toolResults?: unknown[] }>
      onOpenFile: (id: string, type: string, title: string) => void
    }
    expect(props.messages.at(-1)?.toolResults).toHaveLength(2)
    act(() => props.onOpenFile('empty', 'character', '周念'))
    expect(mockProjectState.setSelectedItem).toHaveBeenCalledWith({ id: 'empty', type: 'character', title: '周念' })

    // The real stream hook clears its error when a retry starts. Let the mock
    // perform that same transition; the panel's retry path triggers the render.
    mockStartStream.mockImplementationOnce(() => {
      mockAgentStreamState.error = null
      mockAgentStreamState.retryable = false
    })
    await act(async () => { await new Promise(resolve => setTimeout(resolve, 0)) })
    fireEvent.click(screen.getByRole('button', { name: 'common:retry' }))
    expect(mockStartStream).toHaveBeenCalledTimes(2)
    expect(await screen.findByTestId('next-step-card')).toBeInTheDocument()
  })

  it('offers one way back after a refunded stop of the chapter-1 request, not two buttons for it', async () => {
    mockGetProgress.mockResolvedValue([
      { project_id: 'project-1', written_units: 0, word_count: 0, framework_ready: true },
    ])
    render(<ChatPanel />)
    fireEvent.click(await screen.findByTestId('next-step-start'))
    await waitFor(() => expect(mockStartStream).toHaveBeenCalledTimes(1))

    // The stop is refunded; the progress refresh after the round finds the framework still ready.
    await act(async () => {
      await roundOptions().onComplete([], { stoppedByAuthor: true, producedOutput: false })
    })
    act(() => roundOptions().onQuotaRefunded('stopped'))
    expect(await screen.findByTestId('chat-resend-after-stop')).toBeInTheDocument()
    await act(async () => {})
    expect(screen.queryByTestId('next-step-card')).not.toBeInTheDocument()
    mockGetProgress.mockResolvedValue([])
  })

  const clarificationTurn = (id: string, created: string) => ({
    id, session_id: 'session-1', role: 'assistant', content: '第一章现在还写不了，问题出在大纲本身。',
    created_at: created,
    metadata: '{"status_cards":[{"type":"workflow_stopped","reason":"clarification_needed","question":"要我按默认设定先写第一章吗？"}]}',
  })

  it('does not offer chapter 1 while the AI is waiting for the author to answer its question (history)', async () => {
    mockGetProgress.mockResolvedValue([
      { project_id: 'project-1', written_units: 0, word_count: 0, framework_ready: true },
    ])
    vi.mocked(getRecentMessages).mockResolvedValueOnce([
      { id: 'u-1', session_id: 'session-1', role: 'user', content: '按大纲写第一章正文', created_at: '2026-10-10T03:55:17Z' },
      clarificationTurn('a-1', '2026-10-10T03:55:18Z'),
    ] as never)
    render(<ChatPanel />)

    await waitFor(() => expect(mockGetProgress).toHaveBeenCalled())
    await waitFor(() => expect(screen.getByTestId('mock-message-list')).toBeInTheDocument())
    await act(async () => {})
    expect(screen.queryByTestId('next-step-card')).not.toBeInTheDocument()
    mockGetProgress.mockResolvedValue([])
  })

  it('waits for the history before offering chapter 1, so a pending question is known first', async () => {
    mockGetProgress.mockResolvedValue([
      { project_id: 'project-1', written_units: 0, word_count: 0, framework_ready: true },
    ])
    let resolveHistory: (value: unknown) => void = () => {}
    vi.mocked(getRecentMessages).mockImplementationOnce(() => new Promise((resolve) => { resolveHistory = resolve }) as never)
    render(<ChatPanel />)

    await waitFor(() => expect(mockGetProgress).toHaveBeenCalled())
    await act(async () => {})
    expect(screen.queryByTestId('next-step-card')).not.toBeInTheDocument()

    await act(async () => { resolveHistory([clarificationTurn('a-1', '2026-10-10T03:55:18Z')]) })
    await act(async () => {})
    expect(screen.queryByTestId('next-step-card')).not.toBeInTheDocument()
    mockGetProgress.mockResolvedValue([])
  })

  it('offers chapter 1 again once the author answered and the next round ended without a question', async () => {
    mockGetProgress.mockResolvedValue([
      { project_id: 'project-1', written_units: 0, word_count: 0, framework_ready: true },
    ])
    vi.mocked(getRecentMessages).mockResolvedValueOnce([
      clarificationTurn('a-1', '2026-10-10T03:55:18Z'),
      { id: 'u-2', session_id: 'session-1', role: 'user', content: '先补第一章细纲', created_at: '2026-10-10T04:00:00Z' },
      { id: 'a-2', session_id: 'session-1', role: 'assistant', content: '第一章细纲补好了。', created_at: '2026-10-10T04:01:00Z' },
    ] as never)
    render(<ChatPanel />)

    expect(await screen.findByTestId('next-step-card')).toBeInTheDocument()
    mockGetProgress.mockResolvedValue([])
  })

  it('keeps the offer next to a plain-text AI question that is not a clarification card', async () => {
    mockGetProgress.mockResolvedValue([
      { project_id: 'project-1', written_units: 0, word_count: 0, framework_ready: true },
    ])
    vi.mocked(getRecentMessages).mockResolvedValueOnce([
      { id: 'a-1', session_id: 'session-1', role: 'assistant', content: '大纲写好了。要我按这份大纲开始写第一章吗？', created_at: '2026-10-10T04:01:00Z' },
    ] as never)
    render(<ChatPanel />)

    expect(await screen.findByTestId('next-step-card')).toBeInTheDocument()
    mockGetProgress.mockResolvedValue([])
  })

  it('hides the chapter-1 offer when a live round ends by asking the author a question', async () => {
    mockGetProgress.mockResolvedValue([
      { project_id: 'project-1', written_units: 0, word_count: 0, framework_ready: true },
    ])
    render(<ChatPanel />)
    expect(await screen.findByTestId('next-step-card')).toBeInTheDocument()

    const options = capturedUseAgentStream.options as {
      onWorkflowStopped?: (data: Record<string, unknown>) => void
      onComplete?: (segments: unknown[], meta?: Record<string, unknown>) => Promise<void>
    }
    act(() => {
      options.onWorkflowStopped?.({ reason: 'clarification_needed', question: '要我按默认设定先写第一章吗？' })
    })
    await act(async () => {
      await options.onComplete?.([], {})
    })
    await act(async () => {})
    expect(mockGetProgress.mock.calls.length).toBeGreaterThan(1)
    expect(screen.queryByTestId('next-step-card')).not.toBeInTheDocument()
    mockGetProgress.mockResolvedValue([])
  })

  it('keeps the chapter-1 offer hidden after the author dismisses it', async () => {
    mockGetProgress.mockResolvedValue([
      { project_id: 'project-1', written_units: 0, word_count: 0, framework_ready: true },
    ])
    render(<ChatPanel />)

    await screen.findByTestId('next-step-card')
    fireEvent.click(screen.getByText('chat:nextStep.dismiss'))

    expect(screen.queryByTestId('next-step-card')).not.toBeInTheDocument()
    expect(mockStartStream).not.toHaveBeenCalled()
    mockGetProgress.mockResolvedValue([])
  })

  it('remembers 先不用 for the project after a refresh or re-entry', async () => {
    mockGetProgress.mockResolvedValue([
      { project_id: 'project-1', written_units: 0, word_count: 0, framework_ready: true },
    ])
    const first = render(<ChatPanel />)
    await screen.findByTestId('next-step-card')
    fireEvent.click(screen.getByText('chat:nextStep.dismiss'))
    first.unmount()

    // A fresh mount is what a page reload or leaving and coming back does.
    const second = render(<ChatPanel />)
    await waitFor(() => expect(mockGetProgress).toHaveBeenCalledTimes(2))
    await act(async () => {})
    expect(screen.queryByTestId('next-step-card')).not.toBeInTheDocument()
    second.unmount()

    // Control: the same mount without the remembered 先不用 shows the card again.
    localStorage.removeItem('zenstory_next_step_dismissed_project-1')
    render(<ChatPanel />)
    expect(await screen.findByTestId('next-step-card')).toBeInTheDocument()
    mockGetProgress.mockResolvedValue([])
  })

  const frameworkReady = [{ project_id: 'project-1', written_units: 0, word_count: 0, framework_ready: true }]
  const proseWritten = [{ project_id: 'project-1', written_units: 1, word_count: 800, framework_ready: false }]

  it('drops the chapter-1 offer as soon as the author saves prose by hand, without waiting for a round', async () => {
    mockGetProgress.mockResolvedValue(frameworkReady)
    render(<ChatPanel />)
    expect(await screen.findByTestId('next-step-card')).toBeInTheDocument()
    const callsBeforeSave = mockGetProgress.mock.calls.length

    mockGetProgress.mockResolvedValue(proseWritten)
    await act(async () => { notifyEditorContentSaved('project-1') })

    await waitFor(() => expect(screen.queryByTestId('next-step-card')).not.toBeInTheDocument())
    expect(mockGetProgress.mock.calls.length).toBe(callsBeforeSave + 1)
    expect(mockGetProgress).toHaveBeenLastCalledWith('project-1')
    expect(mockStartStream).not.toHaveBeenCalled()

    // Once the card is gone, later saves (autosave while typing) ask for nothing more.
    await act(async () => { notifyEditorContentSaved('project-1') })
    await act(async () => {})
    expect(mockGetProgress.mock.calls.length).toBe(callsBeforeSave + 1)
    mockGetProgress.mockResolvedValue([])
  })

  it('ignores saves for another project or without a project id', async () => {
    mockGetProgress.mockResolvedValue(frameworkReady)
    render(<ChatPanel />)
    expect(await screen.findByTestId('next-step-card')).toBeInTheDocument()
    const callsBeforeSave = mockGetProgress.mock.calls.length

    mockGetProgress.mockResolvedValue(proseWritten)
    await act(async () => {
      notifyEditorContentSaved('other-project')
      notifyEditorContentSaved('')
    })
    await act(async () => {})

    expect(mockGetProgress.mock.calls.length).toBe(callsBeforeSave)
    expect(screen.getByTestId('next-step-card')).toBeInTheDocument()
    mockGetProgress.mockResolvedValue([])
  })

  it('asks for no progress on save while the framework is not ready and no offer is showing', async () => {
    // An earlier turn: no starter card either (the example card re-reads the progress on save).
    withEarlierTurn()
    mockGetProgress.mockResolvedValue([
      { project_id: 'project-1', written_units: 0, word_count: 0, framework_ready: false },
    ])
    render(<ChatPanel />)
    await waitFor(() => expect(mockGetProgress).toHaveBeenCalledTimes(1))
    await act(async () => {})
    expect(screen.queryByTestId('next-step-card')).not.toBeInTheDocument()

    await act(async () => { notifyEditorContentSaved('project-1') })
    await act(async () => {})
    expect(mockGetProgress).toHaveBeenCalledTimes(1)
    mockGetProgress.mockResolvedValue([])
  })

  it('a slower progress answer from before the save cannot bring the chapter-1 offer back', async () => {
    mockGetProgress.mockResolvedValue(frameworkReady)
    render(<ChatPanel />)
    expect(await screen.findByTestId('next-step-card')).toBeInTheDocument()

    // The round-end refresh leaves first but answers last, with the pre-save state.
    let resolveRoundEnd: (value: unknown) => void = () => {}
    mockGetProgress.mockImplementationOnce(() => new Promise((resolve) => { resolveRoundEnd = resolve }) as never)
    await act(async () => {
      await roundOptions().onComplete([], {})
    })
    mockGetProgress.mockResolvedValue(proseWritten)
    await act(async () => { notifyEditorContentSaved('project-1') })
    await waitFor(() => expect(screen.queryByTestId('next-step-card')).not.toBeInTheDocument())

    await act(async () => { resolveRoundEnd(frameworkReady) })
    await act(async () => {})
    expect(screen.queryByTestId('next-step-card')).not.toBeInTheDocument()
    mockGetProgress.mockResolvedValue([])
  })

  it('asks for no progress on save after the author said 先不用 to the chapter-1 offer', async () => {
    withEarlierTurn()
    mockGetProgress.mockResolvedValue(frameworkReady)
    render(<ChatPanel />)
    await screen.findByTestId('next-step-card')
    fireEvent.click(screen.getByText('chat:nextStep.dismiss'))
    const callsBeforeSave = mockGetProgress.mock.calls.length

    await act(async () => { notifyEditorContentSaved('project-1') })
    await act(async () => {})
    expect(mockGetProgress.mock.calls.length).toBe(callsBeforeSave)
    expect(screen.queryByTestId('next-step-card')).not.toBeInTheDocument()
    mockGetProgress.mockResolvedValue([])
  })

  it('a save does not bring the chapter-1 offer back while the AI waits for an answer', async () => {
    mockGetProgress.mockResolvedValue(frameworkReady)
    vi.mocked(getRecentMessages).mockResolvedValueOnce([
      clarificationTurn('a-1', '2026-10-10T03:55:18Z'),
    ] as never)
    render(<ChatPanel />)
    await waitFor(() => expect(screen.getByTestId('mock-message-list')).toBeInTheDocument())
    await act(async () => {})
    expect(screen.queryByTestId('next-step-card')).not.toBeInTheDocument()

    await act(async () => { notifyEditorContentSaved('project-1') })
    await act(async () => {})
    expect(screen.queryByTestId('next-step-card')).not.toBeInTheDocument()
    mockGetProgress.mockResolvedValue([])
  })

  it('drops the suggestion chips that repeat the chapter-1 card, keeping the others', async () => {
    vi.mocked(fetchSuggestions).mockResolvedValueOnce([
      '写第一章，老周还剩七天',
      '先补陈越的角色卡',
      '调整大纲的节奏',
    ])
    mockGetProgress.mockResolvedValue([
      { project_id: 'project-1', written_units: 0, word_count: 0, framework_ready: true },
    ])
    withEarlierTurn()
    render(<ChatPanel />)
    await screen.findByTestId('next-step-card')

    // The chips MessageInput would show: what ChatPanel passes, minus what it asks to hide.
    const chips = () => {
      const { aiSuggestions, hideSuggestion } = lastMessageInputProps() as unknown as {
        aiSuggestions: string[]
        hideSuggestion?: (suggestion: string) => boolean
      }
      return hideSuggestion ? aiSuggestions.filter((s) => !hideSuggestion(s)) : aiSuggestions
    }
    await waitFor(() => expect(chips()).toEqual(['先补陈越的角色卡', '调整大纲的节奏']))
    // The same filter covers the fallback pool, whose 「开始创作第一章」 repeats the card too.
    expect((lastMessageInputProps() as unknown as { hideSuggestion?: (s: string) => boolean }).hideSuggestion?.('开始创作第一章')).toBe(true)

    // Once the author says 先不用, the card is gone and the chip is the way back in.
    fireEvent.click(screen.getByText('chat:nextStep.dismiss'))
    await waitFor(() => expect(chips()).toEqual(['写第一章，老周还剩七天', '先补陈越的角色卡', '调整大纲的节奏']))
    mockGetProgress.mockResolvedValue([])
  })

  describe('after the author clicks 停止生成', () => {
    type StopOptions = {
      onStart: () => void
      onSessionStarted: (sessionId: string) => void
      onToolResult: (toolName: string, status: string, result?: Record<string, unknown>, error?: string) => void
      onSegmentUpdate: (segmentId: string, content: string) => void
      onToolCall: (toolName: string, args: Record<string, unknown>) => void
      onComplete: (segments: unknown[], meta?: Record<string, unknown>) => Promise<void>
    }
    const stopOptions = () => capturedUseAgentStream.options as StopOptions

    const runRoundThenStop = async (
      round: (options: StopOptions) => void,
      doneMeta: Record<string, unknown> = {},
    ) => {
      vi.mocked(getRecentMessages).mockResolvedValueOnce([{
        id: 'user-1', session_id: 'session-1', role: 'user', content: '写第五章',
        created_at: '2026-10-05T10:00:00Z',
      }] as never)
      mockAgentStreamState.isStreaming = true
      render(<ChatPanel />)
      await waitFor(() => expect(screen.getByTestId('mock-message-list')).toBeInTheDocument())
      await waitFor(() => expect(testQueryClient.getQueryData(['subscription-quota', 'test-user'])).toBeDefined())
      act(() => {
        stopOptions().onStart()
        round(stopOptions())
      })
      fireEvent.click(screen.getByTestId('mock-stop-button'))
      // The note waits for the done that says the author stopped this round.
      expect(screen.queryByTestId('chat-user-stop-note')).not.toBeInTheDocument()
      mockAgentStreamState.isStreaming = false
      await act(async () => {
        await stopOptions().onComplete([], { stoppedByAuthor: true, ...doneMeta })
      })
      return screen.findByTestId('chat-user-stop-note')
    }

    it('says what was written is saved and that the message counts, when both are true', async () => {
      const note = await runRoundThenStop((options) => {
        options.onSessionStarted('session-stop')
        options.onToolResult('edit_file', 'success', { data: { id: 'file-1' } })
      })
      expect(note).toHaveTextContent('已停止 · 已写入的内容已保存 · 本条计入今日 AI 消息')
    })

    it('names the files the server says were written, right after the stop (as after a refresh)', async () => {
      const note = await runRoundThenStop((options) => {
        options.onSessionStarted('session-stop')
        options.onToolResult('create_file', 'success', { data: { id: 'ch-1', title: '雨夜', content: '雨还在下。' } })
      }, { producedOutput: true, writtenFiles: [{ title: '雨夜', words: 1039 }] })
      expect(note).toHaveTextContent('已停止 · 已保存《雨夜》1,039 字 · 本条计入今日 AI 消息')
      expect(screen.getAllByTestId('chat-user-stop-note')).toHaveLength(1)
    })

    it('names unwritten empty files right after the stop even when no file body was saved', async () => {
      const note = await runRoundThenStop((options) => {
        options.onSessionStarted('session-stop')
        options.onToolResult('create_file', 'success', { data: { id: 'f-1', title: '世界观设定', content: '' } })
      }, { charged: true, producedOutput: false, unwrittenFiles: [{ title: '世界观设定', words: null }] })
      expect(note).toHaveTextContent(/^已停止 · 未确认保存《世界观设定》 · 本条计入今日 AI 消息$/)
      expect(note).not.toHaveTextContent('已写入')
    })

    it('never claims a file write when only lookups and an empty chapter happened, while still counting the started round', async () => {
      const note = await runRoundThenStop((options) => {
        options.onSessionStarted('session-stop')
        options.onToolResult('query_files', 'success', {})
        options.onToolResult('edit_file', 'error', {})
        options.onToolResult('create_file', 'success', { id: 'ch-1', title: '第1章', content: '' })
        options.onToolResult('rename_file', 'success', { id: 'ch-1', mutation_applied: false })
      }, { charged: true, producedOutput: false })
      expect(note).toHaveTextContent(/^已停止 · 本条计入今日 AI 消息$/)
      expect(note).not.toHaveTextContent('已写入')
    })

    it('does not mention today\'s count before the server started the round', async () => {
      const early = await runRoundThenStop(() => {})
      expect(early).toHaveTextContent(/^已停止$/)
    })

    it('leaves out the daily count for unlimited plans', async () => {
      mockQuota.value = { ai_conversations: { used: 12, limit: -1, reset_at: null } }
      const note = await runRoundThenStop((options) => {
        options.onSessionStarted('session-stop')
        options.onToolResult('write_chapter', 'success', { mutation_applied: true })
      })
      expect(note).toHaveTextContent('已停止 · 已写入的内容已保存')
      expect(note).not.toHaveTextContent('今日 AI 消息')
    })

    it('saves the text typed in the editor before stopping, so the server keeps that chapter', async () => {
      let finishSave: () => void = () => {}
      const flush = vi.fn(() => new Promise<string>((resolve) => { finishSave = () => resolve('saved') }))
      setOpenEditorFlush(flush)
      try {
        await runRoundThenStop((options) => options.onSessionStarted('session-stop'))
        expect(flush).toHaveBeenCalledTimes(1)
        expect(mockStop).not.toHaveBeenCalled()
        // Waiting for the save does not hide how the round ended.

        // A second click while the save is in flight sends no second stop (which would drop the stream).
        const stopHandlers = mockMessageInput.mock.calls.map(([props]) => props.onCancel).filter(Boolean)
        act(() => stopHandlers.at(-1)?.())
        expect(flush).toHaveBeenCalledTimes(1)

        await act(async () => {
          finishSave()
        })
        expect(mockStop).toHaveBeenCalledTimes(1)
      } finally {
        setOpenEditorFlush(null)
      }
    })

    it("names the open file in the stop when the editor could not save the author's text", async () => {
      const flush = vi.fn(async () => 'failed')
      setOpenEditorFlush(flush, null, () => 'ch-typed')
      try {
        await runRoundThenStop((options) => options.onSessionStarted('session-stop'))
        await waitFor(() => expect(mockStop).toHaveBeenCalledTimes(1))
        // The server then keeps that chapter even if the round is refunded.
        expect(mockStop).toHaveBeenCalledWith({ keepFileIds: ['ch-typed'] })
      } finally {
        setOpenEditorFlush(null)
      }
    })

    it('does not name the open file when its text was saved before stopping', async () => {
      const flush = vi.fn(async () => 'saved')
      setOpenEditorFlush(flush, null, () => 'ch-typed')
      try {
        await runRoundThenStop((options) => options.onSessionStarted('session-stop'))
        await waitFor(() => expect(mockStop).toHaveBeenCalledTimes(1))
        expect(mockStop).toHaveBeenCalledWith(undefined)
      } finally {
        setOpenEditorFlush(null)
      }
    })

    it("leaving mid-round saves the editor first and, if that fails, stops naming the open file before leaving", async () => {
      const flush = vi.fn(async () => 'failed')
      setOpenEditorFlush(flush, null, () => 'ch-typed')
      const back = vi.spyOn(window.history, 'back').mockImplementation(() => {})
      const order: string[] = []
      mockStop.mockImplementation(async () => { order.push('stop') })
      back.mockImplementation(() => { order.push('leave') })
      try {
        mockAgentStreamState.isStreaming = true
        render(<ChatPanel />)
        await waitFor(() => expect(screen.getByTestId('mock-message-list')).toBeInTheDocument())
        // Browser Back while generating opens the leave confirmation.
        act(() => { window.dispatchEvent(new PopStateEvent('popstate', { state: null })) })
        fireEvent.click(await screen.findByTestId('leave-dialog-leave'))
        await waitFor(() => expect(order).toEqual(['stop', 'leave']))
        expect(flush).toHaveBeenCalledTimes(1)
        // keepalive: leaving may unload the document, and the stop has to outlive it.
        expect(mockStop).toHaveBeenCalledWith({ keepFileIds: ['ch-typed'], keepalive: true })
      } finally {
        setOpenEditorFlush(null)
        back.mockRestore()
        mockStop.mockReset()
        mockAgentStreamState.isStreaming = false
      }
    })

    it('leaving mid-round after the editor saved stops the round in a request that outlives the page', async () => {
      const flush = vi.fn(async () => 'saved')
      setOpenEditorFlush(flush, null, () => 'ch-typed')
      const back = vi.spyOn(window.history, 'back').mockImplementation(() => {})
      try {
        mockAgentStreamState.isStreaming = true
        render(<ChatPanel />)
        await waitFor(() => expect(screen.getByTestId('mock-message-list')).toBeInTheDocument())
        act(() => { window.dispatchEvent(new PopStateEvent('popstate', { state: null })) })
        fireEvent.click(await screen.findByTestId('leave-dialog-leave'))
        await waitFor(() => expect(back).toHaveBeenCalled())
        expect(flush).toHaveBeenCalledTimes(1)
        // A dropped connection no longer ends the round, and Back to a page outside the
        // app unloads the document without unmounting the chat: the stop is sent here.
        expect(mockStop).toHaveBeenCalledTimes(1)
        expect(mockStop).toHaveBeenCalledWith({ keepalive: true })
      } finally {
        setOpenEditorFlush(null)
        back.mockRestore()
        mockStop.mockReset()
        mockAgentStreamState.isStreaming = false
      }
    })

    it('leaving mid-round with no editor to save stops the round before leaving', async () => {
      setOpenEditorFlush(null)
      const back = vi.spyOn(window.history, 'back').mockImplementation(() => {})
      try {
        mockAgentStreamState.isStreaming = true
        render(<ChatPanel />)
        await waitFor(() => expect(screen.getByTestId('mock-message-list')).toBeInTheDocument())
        act(() => { window.dispatchEvent(new PopStateEvent('popstate', { state: null })) })
        fireEvent.click(await screen.findByTestId('leave-dialog-leave'))
        await waitFor(() => expect(back).toHaveBeenCalled())
        expect(mockStop).toHaveBeenCalledTimes(1)
        expect(mockStop).toHaveBeenCalledWith({ keepalive: true })
      } finally {
        back.mockRestore()
        mockStop.mockReset()
        mockAgentStreamState.isStreaming = false
      }
    })

    it('stops right away when no editor is open', async () => {
      await runRoundThenStop((options) => options.onSessionStarted('session-stop'))
      expect(mockStop).toHaveBeenCalledTimes(1)
    })

    it('shows the stop note when a stop before run_started ends the round inside stop()', async () => {
      vi.mocked(getRecentMessages).mockResolvedValueOnce([{
        id: 'user-1', session_id: 'session-1', role: 'user', content: '写第五章',
        created_at: '2026-10-05T10:00:00Z',
      }] as never)
      mockAgentStreamState.isStreaming = true
      render(<ChatPanel />)
      await waitFor(() => expect(testQueryClient.getQueryData(['subscription-quota', 'test-user'])).toBeDefined())
      act(() => stopOptions().onStart())
      // No runId yet: the hook drops the connection and completes the round synchronously.
      mockStop.mockImplementationOnce(() => {
        mockAgentStreamState.isStreaming = false
        void stopOptions().onComplete([], { partial: true })
      })
      await act(async () => {
        fireEvent.click(screen.getByTestId('mock-stop-button'))
      })
      expect(mockStop).toHaveBeenCalledTimes(1)
      const note = await screen.findByTestId('chat-user-stop-note')
      expect(note).toHaveTextContent(/^已停止$/)
    })

    it('never mentions today\'s count in a refund note for unlimited plans', async () => {
      mockQuota.value = { ai_conversations: { used: 12, limit: -1, reset_at: null } }
      await runRoundThenStop((options) => options.onSessionStarted('session-stop'))
      const refund = (kind: 'no_progress' | 'error' | 'stopped', removed?: Array<{ id: string; title: string }>) =>
        act(() => (capturedUseAgentStream.options as {
          onQuotaRefunded: (k: typeof kind, r?: typeof removed) => void
        }).onQuotaRefunded(kind, removed))

      refund('stopped', [{ id: 'ch-1', title: '第1章' }])
      const note = await screen.findByTestId('chat-quota-refund-note')
      expect(note).toHaveTextContent('已停止，这一轮还没有开始生成。')
      expect(note).not.toHaveTextContent('第1章')
      expect(note).not.toHaveTextContent('今日 AI 消息')

      refund('no_progress')
      await waitFor(() => expect(screen.queryByTestId('chat-quota-refund-note')).not.toBeInTheDocument())
      refund('error')
      expect(screen.queryByTestId('chat-quota-refund-note')).not.toBeInTheDocument()
    })

    it('clears the note when the next round starts', async () => {
      await runRoundThenStop((options) => options.onSessionStarted('session-stop'))
      act(() => stopOptions().onStart())
      await waitFor(() => expect(screen.queryByTestId('chat-user-stop-note')).not.toBeInTheDocument())
    })

    it('shows only the refund note when the server refunds the stop, never "计入" next to "不计入"', async () => {
      await runRoundThenStop((options) => options.onSessionStarted('session-stop'), { charged: false })
      act(() => (capturedUseAgentStream.options as {
        onQuotaRefunded: (kind: 'no_progress' | 'error' | 'stopped') => void
      }).onQuotaRefunded('stopped'))
      expect(await screen.findByText(/已停止，AI 还没开始生成，不计入今日 AI 消息/)).toBeInTheDocument()
      expect(screen.queryByTestId('chat-user-stop-note')).not.toBeInTheDocument()
      expect(screen.queryByText(/本条计入/)).not.toBeInTheDocument()
    })

    it('says nothing about a stop when the round finished on its own before the stop took effect', async () => {
      vi.mocked(getRecentMessages).mockResolvedValueOnce([{
        id: 'user-1', session_id: 'session-1', role: 'user', content: '写第五章',
        created_at: '2026-10-05T10:00:00Z',
      }] as never)
      mockAgentStreamState.isStreaming = true
      render(<ChatPanel />)
      await waitFor(() => expect(testQueryClient.getQueryData(['subscription-quota', 'test-user'])).toBeDefined())
      act(() => {
        stopOptions().onStart()
        stopOptions().onSessionStarted('session-stop')
        stopOptions().onToolResult('edit_file', 'success', { data: { id: 'file-1' } })
      })
      fireEvent.click(screen.getByTestId('mock-stop-button'))
      mockAgentStreamState.isStreaming = false
      // A normal done (no stop_reason): the reply completed and was charged as completed.
      await act(async () => {
        await stopOptions().onComplete([], { assistantMessageId: 'assistant-done' })
      })
      expect(screen.queryByTestId('chat-user-stop-note')).not.toBeInTheDocument()
      expect(screen.queryByText(/已停止/)).not.toBeInTheDocument()
    })

    it('still counts a stopped round after model start when short narration segments are split by a tool call', async () => {
      // 40 visible characters before a later tool call, 30 after it: not substantial prose, yet model started so round counts.
      const note = await runRoundThenStop((options) => {
        options.onSessionStarted('session-stop')
        options.onSegmentUpdate('seg-1', '甲'.repeat(40))
        options.onToolCall('query_files', {})
        options.onSegmentUpdate('seg-1', '甲'.repeat(40) + '乙'.repeat(30))
      }, { charged: true, producedOutput: false })
      expect(note).toHaveTextContent(/^已停止 · 本条计入今日 AI 消息$/)
      expect(note).not.toHaveTextContent('已写入')
    })

    it('counts one uninterrupted segment of 60 visible characters as real prose', async () => {
      const note = await runRoundThenStop((options) => {
        options.onSessionStarted('session-stop')
        options.onSegmentUpdate('seg-1', '甲'.repeat(40))
        options.onSegmentUpdate('seg-1', '甲'.repeat(60))
      })
      expect(note).toHaveTextContent('已停止 · 本条计入今日 AI 消息')
    })

    it.each([
      // New server receipt: charged=true counts even with no output.
      [{ charged: true, producedOutput: false }, false, '已停止 · 本条计入今日 AI 消息'],
      // New server receipt: charged=false does not count even if local prose arrived.
      [{ charged: false, producedOutput: false }, true, '已停止'],
      // Legacy server without done.charged: no output falls back to not counted.
      [{ producedOutput: false }, false, '已停止'],
      // Legacy server without done.charged: substantial output falls back to counted.
      [{ producedOutput: true }, true, '已停止 · 本条计入今日 AI 消息'],
    ])(
      "prioritizes done.charged over legacy output fallback (%j, streamProse=%s -> %s)",
      async (doneMeta, streamProse, expectedText) => {
        const note = await runRoundThenStop((options) => {
          options.onSessionStarted('session-stop')
          if (streamProse) {
            options.onSegmentUpdate('seg-1', '甲'.repeat(70))
          }
        }, doneMeta)
        expect(note).toHaveTextContent(new RegExp(`^${expectedText}$`))
      },
    )
  })

  describe('新对话 pressed while the AI is writing', () => {
    const newChatButton = () => screen.getByRole('button', { name: 'chat:panel.newSession' })

    afterEach(() => {
      mockStop.mockReset()
      mockReset.mockReset()
      mockWhenStreamClosed.mockReset()
      mockWhenStreamClosed.mockImplementation(async () => {})
      mockAgentStreamState.isStreaming = false
    })

    it('asks first, then ends the round through the server stop before starting the new chat', async () => {
      let closeStream: () => void = () => {}
      mockWhenStreamClosed.mockImplementation(() => new Promise<void>((resolve) => { closeStream = resolve }))
      const order: string[] = []
      mockStop.mockImplementation(async () => { order.push('stop') })
      mockReset.mockImplementation(() => { order.push('reset') })
      vi.mocked(createNewSession).mockImplementation(async () => {
        order.push('new-session')
        return { id: 'session-2' } as never
      })
      mockAgentStreamState.isStreaming = true
      render(<ChatPanel />)
      await waitFor(() => expect(screen.getByTestId('mock-message-list')).toBeInTheDocument())
      order.length = 0

      fireEvent.click(newChatButton())
      expect(await screen.findByTestId('new-chat-while-generating-dialog')).toBeInTheDocument()
      // Nothing is cut off before the author answers.
      expect(order).toEqual([])

      fireEvent.click(screen.getByTestId('new-chat-dialog-confirm'))
      await waitFor(() => expect(order).toEqual(['stop']))
      expect(screen.queryByTestId('new-chat-while-generating-dialog')).not.toBeInTheDocument()
      // The new chat waits until the stopped round has finished on the server (stop card,
      // done, refund), so the round is settled as an author stop, not a dropped connection.
      await waitFor(() => expect(mockWhenStreamClosed).toHaveBeenCalled())
      expect(createNewSession).not.toHaveBeenCalled()

      await act(async () => { closeStream() })
      await waitFor(() => expect(order).toEqual(['stop', 'new-session', 'reset']))
    })

    it('keeps sending blocked after done until the new chat has started', async () => {
      // Between `done` and the stream closing (refund, placeholder clean-up) isStreaming is
      // already false. A message sent then would start in the old session and be cut off by
      // the new chat's reset() with no confirmation.
      let closeStream: () => void = () => {}
      mockWhenStreamClosed.mockImplementation(() => new Promise<void>((resolve) => { closeStream = resolve }))
      mockAgentStreamState.isStreaming = true
      const { rerender } = render(<ChatPanel />)
      await waitFor(() => expect(screen.getByTestId('mock-message-list')).toBeInTheDocument())

      fireEvent.click(newChatButton())
      fireEvent.click(await screen.findByTestId('new-chat-dialog-confirm'))
      await waitFor(() => expect(mockWhenStreamClosed).toHaveBeenCalled())

      // `done` arrived: the hook reports the round as over while its stream is still open.
      mockAgentStreamState.isStreaming = false
      rerender(nextChatPanel())
      await waitFor(() => expect(lastMessageInputProps().sendDisabled).toBe(true))
      expect(lastMessageInputProps().isStopping).toBe(true)
      expect(lastMessageInputProps().onCancel).toBeTypeOf('function')
      await act(async () => { await lastMessageInputProps().onSend('再写一段', []) })
      expect(mockStartStream).not.toHaveBeenCalled()
      expect(mockDraft.clearDraft).not.toHaveBeenCalled()

      await act(async () => { closeStream() })
      await waitFor(() => expect(createNewSession).toHaveBeenCalledTimes(1))
      await waitFor(() => expect(lastMessageInputProps().sendDisabled).toBe(false))
      expect(lastMessageInputProps().isStopping).toBe(false)
    })

    it('keeps the round going when the author chooses to wait', async () => {
      mockAgentStreamState.isStreaming = true
      render(<ChatPanel />)
      await waitFor(() => expect(screen.getByTestId('mock-message-list')).toBeInTheDocument())
      const resetsAfterMount = mockReset.mock.calls.length

      fireEvent.click(newChatButton())
      fireEvent.click(await screen.findByTestId('new-chat-dialog-stay'))

      expect(screen.queryByTestId('new-chat-while-generating-dialog')).not.toBeInTheDocument()
      expect(mockStop).not.toHaveBeenCalled()
      expect(mockReset).toHaveBeenCalledTimes(resetsAfterMount)
      expect(createNewSession).not.toHaveBeenCalled()
    })

    it('keeps a committed new chat when its auxiliary suggestions reject', async () => {
      withEarlierTurn()
      render(<ChatPanel />)
      await waitFor(() => expect(fetchSuggestions).toHaveBeenCalledTimes(1))
      await act(async () => { await Promise.resolve() })
      // Exercise a fresh auxiliary request rather than a valid project-cache hit.
      localStorage.removeItem('zenstory_suggestions_cache_project-1')
      vi.mocked(fetchSuggestions).mockRejectedValueOnce(new Error('Auxiliary suggestions unavailable'))
      fireEvent.click(newChatButton())
      await waitFor(() => expect(fetchSuggestions).toHaveBeenCalledTimes(2))
      await act(async () => { await Promise.resolve() })
      expect(createNewSession).toHaveBeenCalledTimes(1)
      expect(getRecentMessages).toHaveBeenCalledTimes(1)
      expect(toast.error).not.toHaveBeenCalled()
      expect(newChatButton()).toHaveAttribute('aria-busy', 'false')
      expect(newChatButton()).toHaveAttribute('title', 'chat:panel.alreadyNewSession')
      expect(newChatButton()).toBeDisabled()
    })

    it('starts the new chat right away when nothing is generating', async () => {
      withEarlierTurn()
      render(<ChatPanel />)
      await screen.findByTestId('mock-message-list')

      fireEvent.click(newChatButton())

      await waitFor(() => expect(createNewSession).toHaveBeenCalledTimes(1))
      expect(screen.queryByTestId('new-chat-while-generating-dialog')).not.toBeInTheDocument()
      expect(mockStop).not.toHaveBeenCalled()
    })
  })

  it('never pairs a refund note with the used-up card, which would hint at a second limit', async () => {
    mockAgentStreamState.errorCode = 'ERR_QUOTA_AI_DAILY_COST_EXCEEDED'
    mockAgentStreamState.error = 'cost backstop'
    render(<ChatPanel />)
    expect((await screen.findAllByText('今天的免费 AI 消息用完了')).length).toBeGreaterThan(0)

    const options = () => capturedUseAgentStream.options as {
      onQuotaRefunded: (kind: 'no_progress' | 'error') => void
    }
    act(() => options().onQuotaRefunded('error'))
    expect(screen.queryByTestId('chat-quota-refund-note')).not.toBeInTheDocument()
    expect(screen.queryByText('这次出错不计入今日 AI 消息。')).not.toBeInTheDocument()
  })

  it('limits automatic quota prompts per account period while explicit blocked sends still explain', async () => {
    mockAgentStreamState.errorCode = 'ERR_QUOTA_AI_CONVERSATIONS_EXCEEDED'
    mockAgentStreamState.error = 'quota exceeded'
    const first = render(<ChatPanel />)
    const dialog = await screen.findByRole('dialog')
    fireEvent.click(within(dialog).getByRole('button', { name: 'common:closeModal' }))
    first.unmount()
    render(<ChatPanel />)
    await screen.findByTestId('chat-quota-card')
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
    await act(async () => { await lastMessageInputProps().onSend('保留我的新稿', []) })
    expect(await screen.findByRole('dialog')).toBeVisible()
    expect(mockDraft.saveDraft).toHaveBeenCalledWith('保留我的新稿')
    expect(mockStartStream).not.toHaveBeenCalled()
  })

  it('does not reopen a refused quota prompt when the same Beijing reset arrives as ISO data', async () => {
    mockQuota.value = null as never
    mockAgentStreamState.errorCode = 'ERR_QUOTA_AI_CONVERSATIONS_EXCEEDED'
    mockAgentStreamState.error = 'quota exceeded'
    render(<ChatPanel />)
    const dialog = await screen.findByRole('dialog')
    fireEvent.click(within(dialog).getByRole('button', { name: 'common:closeModal' }))
    const offset = 8 * 60 * 60 * 1000
    const nextReset = Math.floor((Date.now() + offset) / 86400000) * 86400000 + 86400000 - offset
    await act(async () => { testQueryClient.setQueryData(['subscription-quota', 'test-user'], {ai_conversations: {used: 3, limit: 3, reset_at: new Date(nextReset).toISOString()}}) })
    await waitFor(() => expect(testQueryClient.getQueryData(['subscription-quota', 'test-user'])).toBeDefined())
    await act(async () => { await new Promise(resolve => setTimeout(resolve, 5)) })
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
    expect(screen.getByTestId('chat-quota-card')).toBeVisible()
  })

  it('quota modal primary action navigates to billing with source', async () => {
    const originalLocation = window.location
    const assignMock = vi.fn()
    Object.defineProperty(window, 'location', {
      value: { ...originalLocation, assign: assignMock },
      writable: true,
      configurable: true,
    })

    try {
      mockAgentStreamState.errorCode = 'ERR_QUOTA_AI_CONVERSATIONS_EXCEEDED'
      mockAgentStreamState.error = 'quota exceeded'
      render(<ChatPanel />)

      const dialog = await screen.findByRole('dialog')
      fireEvent.click(await within(dialog).findByRole('button', { name: '升级专业版' }))
      expect(assignMock).toHaveBeenCalledWith('/dashboard/billing?source=chat_quota_blocked')
    } finally {
      Object.defineProperty(window, 'location', {
        value: originalLocation,
        writable: true,
        configurable: true,
      })
    }
  })

  it('quota modal secondary action navigates to pricing with source', async () => {
    const originalLocation = window.location
    const assignMock = vi.fn()
    Object.defineProperty(window, 'location', {
      value: { ...originalLocation, assign: assignMock },
      writable: true,
      configurable: true,
    })

    try {
      mockAgentStreamState.errorCode = 'ERR_QUOTA_AI_CONVERSATIONS_EXCEEDED'
      mockAgentStreamState.error = 'quota exceeded'
      render(<ChatPanel />)

      await waitFor(() => {
        expect(screen.getByRole('button', { name: '查看套餐权益' })).toBeInTheDocument()
      })

      screen.getByRole('button', { name: '查看套餐权益' }).click()
      expect(assignMock).toHaveBeenCalledWith('/pricing?source=chat_quota_blocked')
    } finally {
      Object.defineProperty(window, 'location', {
        value: originalLocation,
        writable: true,
        configurable: true,
      })
    }
  })

  it('uses cached suggestions on open without refetching in the background', async () => {
    localStorage.setItem(
      'zenstory_suggestions_cache_project-1',
      JSON.stringify({ suggestions: ['继续写第二章'], updatedAt: Date.now() }),
    )

    render(<ChatPanel />)

    await waitFor(() => {
      expect(vi.mocked(getRecentMessages)).toHaveBeenCalled()
    })
    await act(async () => {
      await new Promise((resolve) => setTimeout(resolve, 50))
    })

    expect(vi.mocked(fetchSuggestions)).not.toHaveBeenCalled()
  })

  it('keeps an intentional empty result ready, clears old chips and caches it', async () => {
    vi.mocked(fetchSuggestions).mockResolvedValueOnce([])
    withEarlierTurn()
    render(<ChatPanel />)
    await waitFor(() => expect(lastMessageInputProps().suggestionDisplayState).toBe('ready'))
    expect(lastMessageInputProps().aiSuggestions).toEqual([])
    expect(JSON.parse(localStorage.getItem('zenstory_suggestions_cache_project-1')!).suggestions).toEqual([])
  })

  it('replaces timeout fallback with a late valid empty result', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    try {
      let finish!: (suggestions: string[]) => void
      vi.mocked(fetchSuggestions).mockReturnValueOnce(new Promise(resolve => { finish = resolve }))
      withEarlierTurn()
      render(<ChatPanel />)
      await waitFor(() => expect(vi.mocked(fetchSuggestions)).toHaveBeenCalled())
      await act(async () => { vi.advanceTimersByTime(1600) })
      expect(lastMessageInputProps().suggestionDisplayState).toBe('fallback')
      await act(async () => { finish([]) })
      expect(lastMessageInputProps().suggestionDisplayState).toBe('ready')
      expect(lastMessageInputProps().aiSuggestions).toEqual([])
    } finally { vi.useRealTimers() }
  })

  it('reuses a cached empty successful result without refetching', async () => {
    localStorage.setItem('zenstory_suggestions_cache_project-1',
      JSON.stringify({ suggestions: [], updatedAt: Date.now() }))
    render(<ChatPanel />)
    await waitFor(() => expect(lastMessageInputProps().suggestionDisplayState).toBe('ready'))
    expect(lastMessageInputProps().aiSuggestions).toEqual([])
    expect(vi.mocked(fetchSuggestions)).not.toHaveBeenCalled()
  })

  const REPLY_WITH_OPTIONS = '写好了第一章开头。\n\n想换个方向的话，可以回我一句：\n- 「主角改成女性」\n- 「开头先写一场宫宴」'

  it('leads the chips with the options a finished reply ends with, then fills the rest with a step forward', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    try {
      withEarlierTurn()
      render(<ChatPanel />)
      await waitFor(() => expect(vi.mocked(fetchSuggestions)).toHaveBeenCalledTimes(1))
      await waitFor(() => expect(capturedUseAgentStream.options).not.toBeNull())
      let fill!: (suggestions: string[]) => void
      vi.mocked(fetchSuggestions).mockReturnValueOnce(new Promise(resolve => { fill = resolve }))
      mockStreamSnapshot.items = [{ type: 'content', id: 'reply', content: REPLY_WITH_OPTIONS, timestamp: new Date() }]

      await act(async () => {
        await roundOptions().onComplete([{ type: 'content', id: 'reply', content: REPLY_WITH_OPTIONS }])
      })
      await act(async () => { vi.advanceTimersByTime(1600) })

      // The reply's own options are tappable at once …
      await waitFor(() => expect(lastMessageInputProps().aiSuggestions).toEqual(['主角改成女性', '开头先写一场宫宴']))
      // … and the model fills the last slot, skipping what the reply already offered.
      await act(async () => { fill(['主角改成女性', '按设定写第二章正文', '先列前三章大纲']) })
      await waitFor(() => expect(lastMessageInputProps().aiSuggestions).toEqual(['主角改成女性', '开头先写一场宫宴', '按设定写第二章正文']))
      expect(JSON.parse(localStorage.getItem('zenstory_suggestions_cache_project-1')!).suggestions).toHaveLength(3)
    } finally { vi.useRealTimers() }
  })

  it('opens a chat whose last reply offered options with those options leading the chips', async () => {
    vi.mocked(getRecentMessages).mockResolvedValueOnce([{
      id: 'msg-options', session_id: 'session-1', role: 'assistant', content: REPLY_WITH_OPTIONS,
      tool_calls: null, created_at: '2026-10-05T10:00:00Z', metadata: null,
    }] as never)
    vi.mocked(fetchSuggestions).mockResolvedValueOnce(['按设定写第二章正文'])
    render(<ChatPanel />)

    await waitFor(() => expect(lastMessageInputProps().aiSuggestions).toEqual(['主角改成女性', '开头先写一场宫宴', '按设定写第二章正文']))
  })

  it('keeps the offered options when the request for the rest fails', async () => {
    vi.mocked(getRecentMessages).mockResolvedValueOnce([{
      id: 'msg-options', session_id: 'session-1', role: 'assistant', content: REPLY_WITH_OPTIONS,
      tool_calls: null, created_at: '2026-10-05T10:00:00Z', metadata: null,
    }] as never)
    vi.mocked(fetchSuggestions).mockResolvedValueOnce(null)
    render(<ChatPanel />)

    await waitFor(() => expect(vi.mocked(fetchSuggestions)).toHaveBeenCalledTimes(1))
    expect(lastMessageInputProps().aiSuggestions).toEqual(['主角改成女性', '开头先写一场宫宴'])
    expect(lastMessageInputProps().suggestionDisplayState).toBe('ready')
  })

  it('shows no follow-up chips after a round that ended in an error, even if its reply offered options', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    try {
      withEarlierTurn()
      render(<ChatPanel />)
      await waitFor(() => expect(vi.mocked(fetchSuggestions)).toHaveBeenCalledTimes(1))
      await waitFor(() => expect(capturedUseAgentStream.options).not.toBeNull())
      localStorage.setItem(
        'zenstory_suggestions_cache_project-1',
        JSON.stringify({ suggestions: ['按大纲续写第三章正文'], updatedAt: Date.now() }),
      )
      mockStreamSnapshot.items = [{ type: 'content', id: 'reply', content: REPLY_WITH_OPTIONS, timestamp: new Date() }]
      const options = capturedUseAgentStream.options as unknown as RoundOptions & {
        onError: (message: string, code?: string, retryable?: boolean) => void
        onFileContent: (fileId: string, chunk: string) => void
      }

      await act(async () => {
        options.onFileContent('ch-2', '已经保存的正文')
        options.onError('这一轮写得太久，先停下了。', 'ERR_AGENT_RUN_TIMEOUT', false)
        await options.onComplete([{ type: 'content', id: 'reply', content: REPLY_WITH_OPTIONS }], { partial: true })
      })
      await act(async () => { vi.advanceTimersByTime(20000) })

      // The error note is the next step: no reply options, no /suggest, no chips cached from an earlier round.
      expect(vi.mocked(fetchSuggestions)).toHaveBeenCalledTimes(1)
      expect(lastMessageInputProps().aiSuggestions).toEqual([])
      expect(lastMessageInputProps().suggestionDisplayState).toBe('ready')
      expect(localStorage.getItem('zenstory_suggestions_cache_project-1')).toBeNull()
    } finally { vi.useRealTimers() }
  })

  it('opens a chat whose last round ended in an error without follow-up chips', async () => {
    localStorage.setItem(
      'zenstory_suggestions_cache_project-1',
      JSON.stringify({ suggestions: ['按大纲续写第三章正文'], updatedAt: Date.now() }),
    )
    vi.mocked(getRecentMessages).mockResolvedValueOnce([{
      id: 'msg-interrupted', session_id: 'session-1', role: 'assistant', content: REPLY_WITH_OPTIONS,
      tool_calls: null, created_at: '2026-10-05T10:00:00Z',
      metadata: JSON.stringify({
        stop_reason: 'run_deadline_exceeded',
        stop_outcome: { reason: 'error', charged: true, saved_output: true, written_files: [{ id: 'ch-2', title: '第2章', words: 2908 }] },
      }),
    }] as never)
    render(<ChatPanel />)

    await waitFor(() => expect(lastMessageInputProps().suggestionDisplayState).toBe('ready'))
    expect(vi.mocked(fetchSuggestions)).not.toHaveBeenCalled()
    expect(lastMessageInputProps().aiSuggestions).toEqual([])
    expect(localStorage.getItem('zenstory_suggestions_cache_project-1')).toBeNull()
  })

  it.each<[string, { unfinishedFiles?: string[]; rolledBackFiles?: string[]; unsavedFiles?: string[] }, Record<string, unknown>]>([
    ['empty_file_correction', { unfinishedFiles: ['第一章'] }, { unfinishedFiles: [{ id: 'kept', title: '第一章' }] }],
    // Tool-turn cap hit while a created file still had no text: the same card names the file it removed.
    ['tool_call', { rolledBackFiles: ['第一章'] }, { rolledBackFiles: [{ id: 'gone', title: '第一章' }] }],
    // A whole-chapter rewrite that never got its text: the original stands, the round is unfinished.
    ['chapter_replacement_unsaved', { unsavedFiles: ['第一章'] }, { unsavedFiles: [{ id: 'kept', title: '第一章' }] }],
  ])('shows no follow-up chips after a %s stop with an unwritten file, live and after reload', async (layer, liveFiles, savedFiles) => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    try {
      withEarlierTurn()
      const { unmount } = render(<ChatPanel />)
      await waitFor(() => expect(vi.mocked(fetchSuggestions)).toHaveBeenCalledTimes(1))
      await waitFor(() => expect(capturedUseAgentStream.options).not.toBeNull())
      localStorage.setItem(
        'zenstory_suggestions_cache_project-1',
        JSON.stringify({ suggestions: ['按大纲写第二章'], updatedAt: Date.now() }),
      )
      mockStreamSnapshot.items = [{ type: 'content', id: 'reply', content: REPLY_WITH_OPTIONS, timestamp: new Date() }]
      const options = capturedUseAgentStream.options as unknown as RoundOptions & {
        onIterationExhausted: (layer: string, used: number, max: number, reason: string, lastAgent?: string, limit?: string,
          files?: { unfinishedFiles?: string[]; rolledBackFiles?: string[]; unsavedFiles?: string[] }) => void
      }

      await act(async () => {
        options.onIterationExhausted(layer, 2, 2, 'internal', 'writer', undefined, liveFiles)
        // The stream still ends with done: the round stopped unfinished, it did not fail.
        await options.onComplete([{ type: 'content', id: 'reply', content: REPLY_WITH_OPTIONS }])
      })
      await act(async () => { vi.advanceTimersByTime(20000) })

      expect(vi.mocked(fetchSuggestions)).toHaveBeenCalledTimes(1)
      expect(lastMessageInputProps().aiSuggestions).toEqual([])
      expect(localStorage.getItem('zenstory_suggestions_cache_project-1')).toBeNull()
      unmount()
    } finally { vi.useRealTimers() }

    localStorage.setItem(
      'zenstory_suggestions_cache_project-1',
      JSON.stringify({ suggestions: ['按大纲写第二章'], updatedAt: Date.now() }),
    )
    vi.mocked(fetchSuggestions).mockClear()
    vi.mocked(getRecentMessages).mockResolvedValueOnce([{
      id: 'msg-unfinished', session_id: 'session-1', role: 'assistant', content: REPLY_WITH_OPTIONS,
      tool_calls: null, created_at: '2026-10-05T10:00:00Z',
      metadata: JSON.stringify({
        status_cards: [{ type: 'iteration_exhausted', layer, ...savedFiles }],
      }),
    }] as never)
    render(<ChatPanel />)

    // Wait for the reloaded history itself, not only the suggestion state: under load the chips can
    // report ready a render before the saved message reaches the list.
    await waitFor(() => {
      const lastList = mockMessageList.mock.calls.at(-1)?.[0] as { messages?: Array<{ statusCards?: Array<Record<string, unknown>> }> }
      expect(lastList.messages?.[0]?.statusCards?.[0]).toMatchObject({ layer, ...liveFiles })
    })
    await waitFor(() => expect(lastMessageInputProps().suggestionDisplayState).toBe('ready'))
    expect(vi.mocked(fetchSuggestions)).not.toHaveBeenCalled()
    expect(lastMessageInputProps().aiSuggestions).toEqual([])
    expect(localStorage.getItem('zenstory_suggestions_cache_project-1')).toBeNull()
  })

  it('still leads with the offered options after a saved tool-turn stop that names no files', async () => {
    vi.mocked(getRecentMessages).mockResolvedValueOnce([{
      id: 'msg-limit', session_id: 'session-1', role: 'assistant', content: REPLY_WITH_OPTIONS,
      tool_calls: null, created_at: '2026-10-05T10:00:00Z',
      metadata: JSON.stringify({ status_cards: [{ type: 'iteration_exhausted', layer: 'tool_call', maxIterations: 60 }] }),
    }] as never)
    vi.mocked(fetchSuggestions).mockResolvedValueOnce(['按设定写第二章正文'])
    render(<ChatPanel />)

    await waitFor(() => expect(lastMessageInputProps().aiSuggestions).toEqual(['主角改成女性', '开头先写一场宫宴', '按设定写第二章正文']))
  })

  it('shows no follow-up chips for an incomplete receipt even when there is no legacy card', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    try {
      withEarlierTurn()
      render(<ChatPanel />)
      await waitFor(() => expect(vi.mocked(fetchSuggestions)).toHaveBeenCalledTimes(1))
      await waitFor(() => expect(capturedUseAgentStream.options).not.toBeNull())
      localStorage.setItem('zenstory_suggestions_cache_project-1', JSON.stringify({ suggestions: ['旧建议'], updatedAt: Date.now() }))

      await act(async () => {
        await roundOptions().onComplete([], { deliveryOutcome: {
          reason: 'incomplete', charged: true, savedOutput: true, removedFiles: [], writtenFiles: [],
        } })
        vi.advanceTimersByTime(20_000)
      })

      expect(vi.mocked(fetchSuggestions)).toHaveBeenCalledTimes(1)
      expect(lastMessageInputProps().aiSuggestions).toEqual([])
      expect(localStorage.getItem('zenstory_suggestions_cache_project-1')).toBeNull()
    } finally { vi.useRealTimers() }
  })

  it('does not restore cached suggestions for incomplete receipt-only history', async () => {
    localStorage.setItem('zenstory_suggestions_cache_project-1', JSON.stringify({ suggestions: ['旧建议'], updatedAt: Date.now() }))
    vi.mocked(fetchSuggestions).mockClear()
    vi.mocked(getRecentMessages).mockResolvedValueOnce([{
      id: 'msg-incomplete', session_id: 'session-1', role: 'assistant', content: '', tool_calls: null,
      created_at: '2026-10-05T10:00:00Z', metadata: JSON.stringify({
        stop_outcome: { reason: 'incomplete', charged: true, saved_output: true, written_files: [] },
      }),
    }] as never)

    render(<ChatPanel />)
    await waitFor(() => {
      const props = mockMessageList.mock.calls.at(-1)?.[0] as { messages?: Array<{ stopOutcome?: { reason?: string } }> }
      expect(props.messages?.[0]?.stopOutcome?.reason).toBe('incomplete')
    })
    expect(vi.mocked(fetchSuggestions)).not.toHaveBeenCalled()
    expect(lastMessageInputProps().aiSuggestions).toEqual([])
    expect(localStorage.getItem('zenstory_suggestions_cache_project-1')).toBeNull()
  })

  describe('a /suggest response that arrives after the round moved on', () => {
    type LifecycleOptions = RoundOptions & {
      onStart: () => void
      onError: (message: string, code?: string, retryable?: boolean) => void
      onFileContent: (fileId: string, chunk: string) => void
    }
    const CACHE_KEY = 'zenstory_suggestions_cache_project-1'
    const deferred = () => {
      let resolve!: (suggestions: string[] | null) => void
      const promise = new Promise<string[] | null>((r) => { resolve = r })
      return { promise, resolve }
    }
    const failRound = async (options: LifecycleOptions) => {
      await act(async () => {
        options.onStart()
        options.onFileContent('ch-2', '已经保存的正文')
        options.onError('这一轮写得太久，先停下了。', 'ERR_AGENT_RUN_TIMEOUT', false)
        await options.onComplete([{ type: 'content', id: 'reply', content: '写到一半' }], { partial: true })
      })
    }

    it('from opening the chat writes neither chips nor cache after an error round', async () => {
      const slow = deferred()
      vi.mocked(fetchSuggestions).mockReturnValueOnce(slow.promise)
      withEarlierTurn()
      render(<ChatPanel />)
      await waitFor(() => expect(vi.mocked(fetchSuggestions)).toHaveBeenCalledTimes(1))
      await waitFor(() => expect(capturedUseAgentStream.options).not.toBeNull())

      await failRound(capturedUseAgentStream.options as unknown as LifecycleOptions)
      await act(async () => { slow.resolve(['按大纲续写第三章正文']) })

      expect(lastMessageInputProps().aiSuggestions).toEqual([])
      expect(localStorage.getItem(CACHE_KEY)).toBeNull()
    })

    it('led by the last reply\'s options writes nothing after an error round', async () => {
      const slow = deferred()
      vi.mocked(fetchSuggestions).mockReturnValueOnce(slow.promise)
      vi.mocked(getRecentMessages).mockResolvedValueOnce([{
        id: 'msg-options', session_id: 'session-1', role: 'assistant', content: REPLY_WITH_OPTIONS,
        tool_calls: null, created_at: '2026-10-05T10:00:00Z', metadata: null,
      }] as never)
      render(<ChatPanel />)
      await waitFor(() => expect(lastMessageInputProps().aiSuggestions).toEqual(['主角改成女性', '开头先写一场宫宴']))
      await waitFor(() => expect(capturedUseAgentStream.options).not.toBeNull())

      await failRound(capturedUseAgentStream.options as unknown as LifecycleOptions)
      await act(async () => { slow.resolve(['按设定写第二章正文']) })

      expect(lastMessageInputProps().aiSuggestions).toEqual([])
      expect(localStorage.getItem(CACHE_KEY)).toBeNull()
    })

    it('after a finished round writes nothing once the next round has failed', async () => {
      vi.useFakeTimers({ shouldAdvanceTime: true })
      try {
        withEarlierTurn()
        render(<ChatPanel />)
        await waitFor(() => expect(vi.mocked(fetchSuggestions)).toHaveBeenCalledTimes(1))
        await waitFor(() => expect(capturedUseAgentStream.options).not.toBeNull())
        const options = capturedUseAgentStream.options as unknown as LifecycleOptions
        const slow = deferred()
        vi.mocked(fetchSuggestions).mockReturnValueOnce(slow.promise)
        await act(async () => {
          await options.onComplete([{ type: 'content', id: 'turn-1', content: '第一章写好了' }])
        })
        await act(async () => { vi.advanceTimersByTime(1600) })
        await waitFor(() => expect(vi.mocked(fetchSuggestions)).toHaveBeenCalledTimes(2))

        await failRound(options)
        await act(async () => { slow.resolve(['按大纲写第二章']) })

        expect(lastMessageInputProps().aiSuggestions).toEqual([])
        expect(localStorage.getItem(CACHE_KEY)).toBeNull()
      } finally { vi.useRealTimers() }
    })

    it('from opening the chat is superseded by 换一批', async () => {
      const opening = deferred()
      const manual = deferred()
      vi.mocked(fetchSuggestions).mockReturnValueOnce(opening.promise).mockReturnValueOnce(manual.promise)
      withEarlierTurn()
      render(<ChatPanel />)
      await waitFor(() => expect(vi.mocked(fetchSuggestions)).toHaveBeenCalledTimes(1))
      const refresh = () => (lastMessageInputProps() as unknown as { onRefreshSuggestions: () => Promise<void> }).onRefreshSuggestions()

      await act(async () => { void refresh() })
      await waitFor(() => expect(vi.mocked(fetchSuggestions)).toHaveBeenCalledTimes(2))
      await act(async () => { manual.resolve(['新的一批']) })
      await act(async () => { opening.resolve(['旧的一批']) })

      expect(lastMessageInputProps().aiSuggestions).toEqual(['新的一批'])
      expect(JSON.parse(localStorage.getItem(CACHE_KEY)!).suggestions).toEqual(['新的一批'])
    })

    it('from 换一批 writes nothing after an error round', async () => {
      withEarlierTurn()
      render(<ChatPanel />)
      await waitFor(() => expect(vi.mocked(fetchSuggestions)).toHaveBeenCalledTimes(1))
      await waitFor(() => expect(capturedUseAgentStream.options).not.toBeNull())
      const manual = deferred()
      vi.mocked(fetchSuggestions).mockReturnValueOnce(manual.promise)
      const refresh = () => (lastMessageInputProps() as unknown as { onRefreshSuggestions: () => Promise<void> }).onRefreshSuggestions()

      await act(async () => { void refresh() })
      await waitFor(() => expect(vi.mocked(fetchSuggestions)).toHaveBeenCalledTimes(2))
      await failRound(capturedUseAgentStream.options as unknown as LifecycleOptions)
      await act(async () => { manual.resolve(['按大纲写第二章']) })

      expect(lastMessageInputProps().aiSuggestions).toEqual([])
      expect(localStorage.getItem(CACHE_KEY)).toBeNull()
    })
  })

  it('uses local fallback only when the suggestion request fails', async () => {
    vi.mocked(fetchSuggestions).mockResolvedValueOnce(null)
    withEarlierTurn()
    render(<ChatPanel />)
    await waitFor(() => expect(lastMessageInputProps().suggestionDisplayState).toBe('fallback'))
    expect(localStorage.getItem('zenstory_suggestions_cache_project-1')).toBeNull()
  })

  it('does not poll suggestions while the user is idle', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    try {
      vi.mocked(getRecentMessages).mockResolvedValueOnce([
        {
          id: 'msg-idle-1',
          session_id: 'session-1',
          role: 'assistant',
          content: '上一轮的回复',
          tool_calls: null,
          created_at: '2026-10-05T10:00:00Z',
          metadata: null,
        },
      ] as never)

      render(<ChatPanel />)

      await waitFor(() => {
        expect(vi.mocked(fetchSuggestions)).toHaveBeenCalledTimes(1)
      })

      await act(async () => {
        vi.advanceTimersByTime(30000)
      })

      expect(vi.mocked(fetchSuggestions)).toHaveBeenCalledTimes(1)
    } finally {
      vi.useRealTimers()
    }
  })

  it('requests suggestions once after a completed turn', async () => {
    localStorage.setItem(
      'zenstory_suggestions_cache_project-1',
      JSON.stringify({ suggestions: ['继续写第二章'], updatedAt: Date.now() }),
    )
    vi.useFakeTimers({ shouldAdvanceTime: true })
    try {
      withEarlierTurn()
      render(<ChatPanel />)
      await waitFor(() => expect(capturedUseAgentStream.options).not.toBeNull())

      const options = capturedUseAgentStream.options as {
        onComplete: (segments: unknown[]) => Promise<void>
      }
      await act(async () => {
        await options.onComplete([{ type: 'content', id: 'turn-1', content: '第一章写好了' }])
      })
      await act(async () => {
        vi.advanceTimersByTime(20000)
      })

      expect(vi.mocked(fetchSuggestions)).toHaveBeenCalledTimes(1)
      expect(lastMessageInputProps().aiSuggestions).toEqual([])
      expect(lastMessageInputProps().suggestionDisplayState).toBe('ready')
    } finally {
      vi.useRealTimers()
    }
  })
})

type CapturedStreamOptions = {
  onComplete: (segments: unknown[], meta?: Record<string, unknown>) => Promise<void>
  onSessionStarted: (sessionId: string) => void
  onError: (message?: string, code?: string, retryable?: boolean) => void
  onQuotaRefunded: (kind: 'no_progress' | 'error') => void
}
const streamOptions = () => capturedUseAgentStream.options as unknown as CapturedStreamOptions
const lastUndoBlocked = () =>
  (mockMessageList.mock.calls.at(-1)?.[0] as { undoBlocked: ReadonlySet<string> }).undoBlocked
const lastMessageListProps = () => mockMessageList.mock.calls.at(-1)?.[0] as {
  messages?: Array<{ role: string; content: string }>
  onUndo?: (target: { fileId: string; beforeVersionNumber: number; expectedAfterUpdatedAt: string }) => void
}

describe('ChatPanel new-author flow', () => {
  beforeEach(() => {
    mockFirstWork.get.mockReset().mockResolvedValue(inactiveFirstWork)
    vi.clearAllMocks()
    sessionStorage.clear()
    capturedUseAgentStream.options = null
    mockStreamSnapshot.items = []
    mockAgentStreamState.isStreaming = false
    mockAgentStreamState.isThinking = false
    mockAgentStreamState.thinkingContent = ''
    mockAgentStreamState.error = null
    mockAgentStreamState.errorCode = null
    mockAgentStreamState.retryable = false
    localStorage.removeItem('zenstory_suggestions_cache_project-1')
    localStorage.removeItem('zenstory_inspiration_project-1')
    mockQuota.value = { ai_conversations: { used: 2, limit: 10, reset_at: null } }
    mockProjectState.currentProjectId = 'project-1'
    mockProjectState.selectedItem = null
    mockProjectState.currentProject = { id: 'project-1', name: '外卖小哥看见倒计时' }
    mockDraft.draft = ''
    mockDraft.saveDraft.mockReturnValue(true)
  })

  it('sends the dashboard idea exactly as written and tags the request as the dashboard entry', async () => {
    const idea = '一个外卖小哥每次送单都能看见客户头顶的倒计时'
    localStorage.setItem('zenstory_inspiration_project-1', JSON.stringify({
      content: idea,
      projectType: 'short',
      timestamp: Date.now(),
    }))

    render(<ChatPanel />)

    await waitFor(() => expect(mockStartStream).toHaveBeenCalledTimes(1), { timeout: 3000 })
    const request = mockStartStream.mock.calls[0][0] as { message: string; metadata: Record<string, unknown> }
    expect(request.message).toBe(idea)
    expect(request.metadata.entry).toBe('dashboard_idea')
    expect(localStorage.getItem('zenstory_inspiration_project-1')).toBeNull()

    await waitFor(() => {
      expect(lastMessageListProps().messages?.map((m) => [m.role, m.content])).toEqual([['user', idea]])
    })
  })


  it('recovers an oversized stored idea into the draft without replacing existing typed text or sending', async () => {
    const idea = '文'.repeat(20001)
    mockDraft.draft = '尚未发送的补充要求'
    localStorage.setItem('zenstory_inspiration_project-1', JSON.stringify({ content: idea, timestamp: Date.now() }))
    render(<ChatPanel />)
    await waitFor(() => expect(mockDraft.saveDraft).toHaveBeenCalledWith(`尚未发送的补充要求\n\n${idea}`))
    await act(() => new Promise((resolve) => setTimeout(resolve, 650)))
    expect(mockStartStream).not.toHaveBeenCalled()
    expect(mockDraft.clearDraft).not.toHaveBeenCalled()
  })


  it('keeps the source idea when draft persistence fails, including an expired legacy entry', async () => {
    const idea = '文'.repeat(20001)
    const stored = JSON.stringify({ content: idea, timestamp: Date.now() - 6 * 60 * 1000 })
    mockDraft.saveDraft.mockReturnValue(false)
    localStorage.setItem('zenstory_inspiration_project-1', stored)
    render(<ChatPanel />)
    await waitFor(() => expect(mockDraft.saveDraft).toHaveBeenCalledWith(idea))
    expect(localStorage.getItem('zenstory_inspiration_project-1')).toBe(stored)
    expect(mockStartStream).not.toHaveBeenCalled()
  })

  it('automatically sends a stored idea at the 20000 character boundary', async () => {
    const idea = '文'.repeat(20000)
    localStorage.setItem('zenstory_inspiration_project-1', JSON.stringify({ content: idea, timestamp: Date.now() }))
    render(<ChatPanel />)
    await waitFor(() => expect(mockStartStream).toHaveBeenCalledTimes(1), { timeout: 3000 })
    expect(mockStartStream.mock.calls[0][0].message).toBe(idea)
  })

  it('does not tag ordinary sends from the input box', async () => {
    render(<ChatPanel />)
    await waitFor(() => expect(screen.getByTestId('mock-message-input')).toBeInTheDocument())

    await act(async () => { await lastMessageInputProps().onSend('写第二章', []) })

    const request = mockStartStream.mock.calls[0][0] as { message: string; metadata: Record<string, unknown> }
    expect(request.message).toBe('写第二章')
    expect(request.metadata).not.toHaveProperty('entry')
  })

  it('jumps back to the latest message after sending, even when the author had scrolled up', async () => {
    vi.mocked(getRecentMessages).mockResolvedValueOnce([
      { id: 'u-1', session_id: 'session-1', role: 'user', content: '写第一章', created_at: '2026-10-08T10:00:00Z' },
      { id: 'a-1', session_id: 'session-1', role: 'assistant', content: '第一章写好了', created_at: '2026-10-08T10:01:00Z' },
    ] as never)
    render(<ChatPanel />)
    await waitFor(() => expect(lastMessageListProps()?.messages).toHaveLength(2))

    // The author scrolls up to re-read the first chapter.
    const scroller = screen.getByTestId('message-list')
    Object.defineProperty(scroller, 'scrollHeight', { configurable: true, value: 2000 })
    Object.defineProperty(scroller, 'clientHeight', { configurable: true, value: 400 })
    Object.defineProperty(scroller, 'scrollTop', { configurable: true, writable: true, value: 0 })
    fireEvent.scroll(scroller)
    expect(screen.getByRole('button', { name: 'chat:panel.jumpToLatest' })).toBeInTheDocument()
    mockScrollToBottom.mockClear()

    await act(async () => { await lastMessageInputProps().onSend('继续写第二章', []) })

    await waitFor(() => expect(mockScrollToBottom).toHaveBeenCalledWith(false))
    expect(screen.queryByRole('button', { name: 'chat:panel.jumpToLatest' })).not.toBeInTheDocument()
  })

  it('keeps following the bottom while loaded history finishes rendering, until the author touches the list', async () => {
    // Lazily rendered Markdown grows the list after the first scroll-to-bottom; reloads used to stop
    // one round short of the latest reply (2026-10-12 production audit).
    const resizeCallbacks: Array<(entries: Array<{ target: Element }>) => void> = []
    vi.stubGlobal('ResizeObserver', class {
      constructor(callback: (entries: Array<{ target: Element }>) => void) { resizeCallbacks.push(callback) }
      observe() {}
      disconnect() {}
    })
    try {
      vi.mocked(getRecentMessages).mockResolvedValueOnce([
        { id: 'u-1', session_id: 'session-1', role: 'user', content: '写第一章', created_at: '2026-10-08T10:00:00Z' },
        { id: 'a-1', session_id: 'session-1', role: 'assistant', content: '第一章写好了', created_at: '2026-10-08T10:01:00Z' },
      ] as never)
      render(<ChatPanel />)
      await waitFor(() => expect(lastMessageListProps()?.messages).toHaveLength(2))
      expect(resizeCallbacks.length).toBeGreaterThan(0)
      const content = screen.getByTestId('message-list').firstElementChild!
      const contentGrows = () => act(() => resizeCallbacks.forEach((callback) => callback([{ target: content }])))

      mockScrollToBottom.mockClear()
      contentGrows()
      expect(mockScrollToBottom).toHaveBeenCalledWith(false)

      // The author starts scrolling: later growth no longer drags the list down.
      fireEvent.wheel(screen.getByTestId('message-list'))
      mockScrollToBottom.mockClear()
      contentGrows()
      expect(mockScrollToBottom).not.toHaveBeenCalled()
    } finally {
      vi.unstubAllGlobals()
    }
  })

  it('keeps a reader at the bottom when the list gets shorter, e.g. when the chips appear above the input', async () => {
    // Reopening a work: the chips row appeared after the first scroll-to-bottom and pushed the
    // latest reply out of view (2026-10-20 new-user audit, 3 of 3 reopens).
    const resize: Array<(entries: Array<{ target: Element }>) => void> = []
    vi.stubGlobal('ResizeObserver', class {
      constructor(callback: (entries: Array<{ target: Element }>) => void) { resize.push(callback) }
      observe() {}
      disconnect() {}
    })
    try {
      vi.mocked(getRecentMessages).mockResolvedValueOnce([
        { id: 'u-1', session_id: 'session-1', role: 'user', content: '写第一章', created_at: '2026-10-08T10:00:00Z' },
        { id: 'a-1', session_id: 'session-1', role: 'assistant', content: '第一章写好了', created_at: '2026-10-08T10:01:00Z' },
      ] as never)
      render(<ChatPanel />)
      await waitFor(() => expect(lastMessageListProps()?.messages).toHaveLength(2))
      const scroller = screen.getByTestId('message-list')
      Object.defineProperty(scroller, 'scrollHeight', { configurable: true, value: 2000 })
      Object.defineProperty(scroller, 'clientHeight', { configurable: true, value: 400 })
      Object.defineProperty(scroller, 'scrollTop', { configurable: true, writable: true, value: 1600 })
      fireEvent.scroll(scroller)
      // History has settled (the author touched the list): content growth alone is no longer followed.
      fireEvent.wheel(scroller)
      const listShrinks = () => act(() => resize.forEach((callback) => callback([{ target: scroller }])))

      mockScrollToBottom.mockClear()
      listShrinks()
      expect(mockScrollToBottom).toHaveBeenCalledWith(false)

      // A reader who scrolled up to re-read is left where they are.
      scroller.scrollTop = 0
      fireEvent.scroll(scroller)
      mockScrollToBottom.mockClear()
      listShrinks()
      expect(mockScrollToBottom).not.toHaveBeenCalled()
    } finally {
      vi.unstubAllGlobals()
    }
  })

  it('explains a used-up day above the input and opens the wall on send instead of a silent grey button', async () => {
    mockQuota.value = { ai_conversations: { used: 10, limit: 10, reset_at: '2026-10-09T16:00:00Z' } }
    render(<ChatPanel />)

    const card = await screen.findByTestId('chat-quota-card')
    await waitFor(() => expect(card).toHaveTextContent('今天的 10 条免费 AI 消息用完了'))
    expect(card).toHaveTextContent('北京时间 10月10日 00:00 恢复')
    expect(card).toHaveTextContent('开通 Pro')
    // Only the daily message count is ever named.
    expect(card.textContent).not.toMatch(/¥|成本|费用/)

    // Drafting stays open; send / Enter stay live and explain instead of doing nothing.
    await waitFor(() => expect(lastMessageInputProps().onBlockedSend).toBeTypeOf('function'))
    expect(lastMessageInputProps().sendDisabled).toBe(false)
    expect(screen.getByTestId('mock-input-textarea')).not.toBeDisabled()
    expect(lastMessageInputProps().placeholder).toBe('可先记下灵感，留在这里稍后发送…')

    act(() => lastMessageInputProps().onBlockedSend?.())
    expect(await screen.findByText('北京时间明天 00:00 恢复。想接着写，可以开通 Pro，AI 消息不限条数。')).toBeInTheDocument()
    expect(mockStartStream).not.toHaveBeenCalled()
  })

  it('waits for the 10th message to finish before showing the used-up card', async () => {
    mockQuota.value = { ai_conversations: { used: 10, limit: 10, reset_at: null } }
    mockAgentStreamState.isStreaming = true
    render(<ChatPanel />)
    await waitFor(() => expect(testQueryClient.getQueryData(['subscription-quota', 'test-user'])).toBeDefined())
    await act(async () => {})
    expect(screen.queryByTestId('chat-quota-card')).not.toBeInTheDocument()
    expect(lastMessageInputProps().placeholder).toBe('正在写作中，可先记下新想法…')

    // The round ends (done): the panel re-renders idle.
    mockAgentStreamState.isStreaming = false
    await act(async () => {
      await (capturedUseAgentStream.options as {
        onComplete: (segments: unknown[], meta?: Record<string, unknown>) => Promise<void>
      }).onComplete([], { assistantMessageId: 'assistant-10' })
    })
    expect(await screen.findByTestId('chat-quota-card')).toBeInTheDocument()
  })

  it('keeps a programmatic send (dashboard idea, resend) as the draft while the day is used up', async () => {
    mockQuota.value = { ai_conversations: { used: 10, limit: 10, reset_at: null } }
    vi.mocked(getRecentMessages).mockResolvedValueOnce([{
      id: 'assistant-1', session_id: 'session-1', role: 'assistant', content: '大纲写好了',
      created_at: '2026-10-09T10:00:00Z',
    }] as never)
    render(<ChatPanel />)
    await screen.findByTestId('chat-quota-card')
    await waitFor(() => expect(screen.getByTestId('mock-message-list')).toBeInTheDocument())

    await act(async () => {
      await lastMessageInputProps().onSend('写第二章', [])
    })

    expect(mockStartStream).not.toHaveBeenCalled()
    expect(mockDraft.saveDraft).toHaveBeenCalledWith('写第二章')
    expect(lastMessageListProps().messages?.some((m) => m.content === '写第二章')).toBe(false)
  })

  it('puts a message the server refused for the daily limit back into the input', async () => {
    vi.mocked(getRecentMessages).mockResolvedValueOnce([{
      id: 'assistant-1', session_id: 'session-1', role: 'assistant', content: '大纲写好了',
      created_at: '2026-10-09T10:00:00Z',
    }] as never)
    render(<ChatPanel />)
    await waitFor(() => expect(screen.getByTestId('mock-message-list')).toBeInTheDocument())
    await waitFor(() => expect(capturedUseAgentStream.options).not.toBeNull())
    await waitFor(() => expect(lastMessageInputProps().sendDisabled).toBe(false))

    await act(async () => {
      await lastMessageInputProps().onSend('写第二章', [])
    })
    expect(mockStartStream).toHaveBeenCalledTimes(1)
    expect(lastMessageListProps().messages?.some((m) => m.content === '写第二章')).toBe(true)

    act(() => streamOptions().onError('quota exceeded', 'ERR_QUOTA_AI_CONVERSATIONS_EXCEEDED', false))

    expect(mockDraft.saveDraft).toHaveBeenCalledWith('写第二章')
    expect(lastMessageListProps().messages?.some((m) => m.content === '写第二章')).toBe(false)
  })

  it('keeps what the author typed after sending when the server refuses the round for the daily limit', async () => {
    render(<ChatPanel />)
    await waitFor(() => expect(capturedUseAgentStream.options).not.toBeNull())
    await waitFor(() => expect(lastMessageInputProps().sendDisabled).toBe(false))

    // The box was emptied by the send; the author starts the next request right away.
    mockDraft.draft = '再补一句：主角怕水'
    await act(async () => {
      await lastMessageInputProps().onSend('写第二章', [])
    })
    act(() => streamOptions().onError('quota exceeded', 'ERR_QUOTA_AI_CONVERSATIONS_EXCEEDED', false))

    expect(mockDraft.saveDraft).toHaveBeenCalledTimes(1)
    expect(mockDraft.saveDraft).toHaveBeenCalledWith('写第二章\n\n再补一句：主角怕水')
  })

  describe('a round the server refused because the network allowance is used up', () => {
    const code = 'ERR_QUOTA_FREE_NETWORK_DAILY_EXCEEDED'
    const copy = '当前网络今日免费体验额度已用完，请明天再试或升级。'

    const refuse = () => act(() => {
      mockAgentStreamState.error = copy
      mockAgentStreamState.errorCode = code
      mockAgentStreamState.retryable = true
      streamOptions().onError(copy, code, true)
    })

    afterEach(() => {
      mockAgentStreamState.error = null
      mockAgentStreamState.errorCode = null
      mockAgentStreamState.retryable = false
    })

    it('explains neutrally, returns the words, offers upgrade, and keeps sending available', async () => {
      render(<ChatPanel />)
      await waitFor(() => expect(capturedUseAgentStream.options).not.toBeNull())
      await waitFor(() => expect(lastMessageInputProps().sendDisabled).toBe(false))

      await act(async () => {
        await lastMessageInputProps().onSend('写第二章', ['skill-1'])
      })
      expect(mockStartStream).toHaveBeenCalledTimes(1)
      refuse()

      const panel = await screen.findByRole('alert')
      expect(panel).toHaveTextContent('当前网络今日免费体验额度已用完')
      expect(panel).toHaveTextContent('请明天再试')
      expect(panel).not.toHaveTextContent(/\d+\s*条|\d+\s*个账号|¥|成本|预算|作弊|滥用/)
      // It says nothing about this account's own messages, and shows no used-up-account card.
      expect(screen.queryByTestId('chat-quota-card')).not.toBeInTheDocument()
      expect(screen.queryByText('今天的免费 AI 消息用完了')).not.toBeInTheDocument()
      expect(within(panel).queryByRole('button', { name: 'common:retry' })).not.toBeInTheDocument()
      expect(within(panel).getByRole('button', { name: '升级专业版' })).toBeInTheDocument()
      // The words come back; the server decides the next send (the author may change networks).
      expect(lastMessageInputProps().refusedSend).toEqual(expect.objectContaining({ message: '写第二章', skillIds: ['skill-1'] }))
      expect(lastMessageListProps().messages?.some((m) => m.content === '写第二章')).toBe(false)
      expect(lastMessageInputProps().onBlockedSend).toBeUndefined()
      expect(mockStartStream).toHaveBeenCalledTimes(1)
      // The account's own messages are not used up: this must not count as that in the funnel.
      expect(mockReportActivationEvent).not.toHaveBeenCalledWith('test-user', expect.objectContaining({
        event_name: 'ai_send_blocked_quota',
      }))
    })

    it('keeps the staged attachments when a first send is refused', async () => {
      render(<ChatPanel />)
      await waitFor(() => expect(capturedUseAgentStream.options).not.toBeNull())
      await waitFor(() => expect(lastMessageInputProps().sendDisabled).toBe(false))
      mockAttachments.fileIds = ['file-outline']
      mockAttachments.clearMaterials.mockClear()
      await act(async () => {
        await lastMessageInputProps().onSend('写第二章', [])
      })
      refuse()
      await act(async () => {
        await (capturedUseAgentStream.options as { onComplete: (segments: unknown[]) => Promise<void> }).onComplete([])
      })
      expect(mockAttachments.clearMaterials).not.toHaveBeenCalled()
      mockAttachments.fileIds = []
    })

    it('keeps a manual retry, with its request, when there is no bubble to give back', async () => {
      render(<ChatPanel />)
      await waitFor(() => expect(capturedUseAgentStream.options).not.toBeNull())
      await waitFor(() => expect(lastMessageInputProps().sendDisabled).toBe(false))
      mockAgentStreamState.error = 'failed'
      mockAgentStreamState.retryable = true
      await act(async () => {
        await lastMessageInputProps().onSend('写第二章', [])
      })
      await act(async () => { fireEvent.click(await screen.findByRole('button', { name: 'common:retry' })) })
      expect(mockStartStream).toHaveBeenCalledTimes(2)
      mockDraft.saveDraft.mockClear()
      refuse()
      // The mocked hook does not re-render on its own the way the real one does.
      act(() => { (capturedUseAgentStream.options as { onStart: () => void }).onStart() })

      const panel = await screen.findByRole('alert')
      expect(panel).toHaveTextContent('当前网络今日免费体验额度已用完')
      expect(panel).not.toHaveTextContent('输入框')
      expect(mockDraft.saveDraft).not.toHaveBeenCalled()
      expect(lastMessageListProps().messages?.some((m) => m.content === '写第二章')).toBe(true)
      await act(async () => { fireEvent.click(within(panel).getByRole('button', { name: 'common:retry' })) })
      expect(mockStartStream).toHaveBeenCalledTimes(3)
    })

    it('drops the refusal once the account turns out to have no daily limit', async () => {
      render(<ChatPanel />)
      await waitFor(() => expect(capturedUseAgentStream.options).not.toBeNull())
      await waitFor(() => expect(lastMessageInputProps().sendDisabled).toBe(false))
      await act(async () => {
        await lastMessageInputProps().onSend('写第二章', [])
      })
      mockClearError.mockClear()
      mockQuota.value = { ai_conversations: { used: 0, limit: -1, reset_at: null } }
      refuse()
      await waitFor(() => expect(mockClearError).toHaveBeenCalled())
    })

    it('clears the refusal at the next Beijing midnight', async () => {
      vi.useFakeTimers({ shouldAdvanceTime: true })
      try {
        vi.setSystemTime(new Date('2026-10-09T15:59:58Z'))
        render(<ChatPanel />)
        await waitFor(() => expect(capturedUseAgentStream.options).not.toBeNull())
        await waitFor(() => expect(lastMessageInputProps().sendDisabled).toBe(false))
        await act(async () => {
          await lastMessageInputProps().onSend('写第二章', [])
        })
        refuse()
        expect(await screen.findByRole('alert')).toBeInTheDocument()
        mockClearError.mockClear()
        await act(async () => {
          vi.advanceTimersByTime(3000)
        })
        expect(mockClearError).toHaveBeenCalledTimes(1)
      } finally {
        vi.useRealTimers()
      }
    })
  })

  describe('a round the server refused because the account is busy', () => {
    const code = 'ERR_ACCOUNT_RUNS_BUSY'

    const refuse = () => act(() => {
      mockAgentStreamState.error = '已有任务正在进行，请等待完成或停止当前任务后再试。'
      mockAgentStreamState.errorCode = code
      mockAgentStreamState.retryable = true
      streamOptions().onError(mockAgentStreamState.error, code, true)
    })

    afterEach(() => {
      mockAgentStreamState.error = null
      mockAgentStreamState.errorCode = null
      mockAgentStreamState.retryable = false
    })

    it('puts the words back, drops the bubble, explains, and does not send again', async () => {
      render(<ChatPanel />)
      await waitFor(() => expect(capturedUseAgentStream.options).not.toBeNull())
      await waitFor(() => expect(lastMessageInputProps().sendDisabled).toBe(false))

      await act(async () => {
        await lastMessageInputProps().onSend('写第二章', ['skill-1'])
      })
      refuse()

      expect(mockDraft.saveDraft).toHaveBeenCalledWith('写第二章')
      expect(lastMessageListProps().messages?.some((m) => m.content === '写第二章')).toBe(false)
      expect(lastMessageInputProps().refusedSend?.message).toBe('写第二章')
      expect(mockStartStream).toHaveBeenCalledTimes(1)
      const alert = await screen.findByRole('alert')
      expect(within(alert).getByText('已有任务正在进行，请等待完成或停止当前任务后再试。')).toBeVisible()
      expect(within(alert).getByText('chat:panel.accountRunsBusyTitle')).toBeVisible()
      // The words are back in the input: a retry button would send a second, bubble-less copy.
      expect(within(alert).queryByRole('button', { name: 'common:retry' })).not.toBeInTheDocument()
      expect(screen.queryByRole('dialog')).not.toBeInTheDocument()
    })

    it('leaves staged attachments and quotes in place when the refused round finishes', async () => {
      render(<ChatPanel />)
      await waitFor(() => expect(capturedUseAgentStream.options).not.toBeNull())
      await waitFor(() => expect(lastMessageInputProps().sendDisabled).toBe(false))
      mockAttachments.fileIds = ['file-outline']
      mockAttachments.clearMaterials.mockClear()
      await act(async () => {
        await lastMessageInputProps().onSend('写第二章', [])
      })
      refuse()
      // The hook finishes the refused round through onComplete, as it does for any error.
      await act(async () => {
        await (capturedUseAgentStream.options as { onComplete: (...args: unknown[]) => Promise<void> })
          .onComplete([])
      })
      expect(mockAttachments.clearMaterials).not.toHaveBeenCalled()
    })

    it('keeps the bubble, the request and the manual retry when a retry of a stored message is refused', async () => {
      render(<ChatPanel />)
      await waitFor(() => expect(capturedUseAgentStream.options).not.toBeNull())
      await waitFor(() => expect(lastMessageInputProps().sendDisabled).toBe(false))
      // An earlier round failed after it was stored: the panel offers the manual retry.
      mockAgentStreamState.error = 'failed'
      mockAgentStreamState.retryable = true
      await act(async () => {
        await lastMessageInputProps().onSend('写第二章', [])
      })
      const retry = await screen.findByRole('button', { name: 'common:retry' })
      await act(async () => { fireEvent.click(retry) })
      expect(mockStartStream).toHaveBeenCalledTimes(2)
      mockDraft.saveDraft.mockClear()
      refuse()
      expect(mockDraft.saveDraft).not.toHaveBeenCalled()
      expect(lastMessageListProps().messages?.some((m) => m.content === '写第二章')).toBe(true)
      expect(await screen.findByRole('button', { name: 'common:retry' })).toBeVisible()
      expect(mockStartStream).toHaveBeenCalledTimes(2)
    })

    it('keeps what the author typed after sending', async () => {
      render(<ChatPanel />)
      await waitFor(() => expect(capturedUseAgentStream.options).not.toBeNull())
      await waitFor(() => expect(lastMessageInputProps().sendDisabled).toBe(false))
      mockDraft.draft = '再补一句：主角怕水'
      await act(async () => {
        await lastMessageInputProps().onSend('写第二章', [])
      })
      refuse()
      expect(mockDraft.saveDraft).toHaveBeenCalledTimes(1)
      expect(mockDraft.saveDraft).toHaveBeenCalledWith('写第二章\n\n再补一句：主角怕水')
    })
  })

  it('treats a plan without daily AI messages (limit 0) like the home page does: never "used up"', async () => {
    mockQuota.value = { ai_conversations: { used: 0, limit: 0, reset_at: null } }
    render(<ChatPanel />)
    await waitFor(() => expect(lastMessageInputProps().sendDisabled).toBe(false))
    await act(async () => {
      await new Promise((resolve) => setTimeout(resolve, 0))
    })
    expect(screen.queryByTestId('chat-quota-card')).not.toBeInTheDocument()
    expect(screen.queryByText(/今天的 0 条/)).not.toBeInTheDocument()
    expect(lastMessageInputProps().onBlockedSend).toBeUndefined()
  })

  it('keeps the bubble when an accepted round fails for another reason', async () => {
    vi.mocked(getRecentMessages).mockResolvedValueOnce([{
      id: 'assistant-1', session_id: 'session-1', role: 'assistant', content: '大纲写好了',
      created_at: '2026-10-09T10:00:00Z',
    }] as never)
    render(<ChatPanel />)
    await waitFor(() => expect(screen.getByTestId('mock-message-list')).toBeInTheDocument())
    await waitFor(() => expect(capturedUseAgentStream.options).not.toBeNull())
    await waitFor(() => expect(lastMessageInputProps().sendDisabled).toBe(false))

    await act(async () => {
      await lastMessageInputProps().onSend('写第三章', [])
    })
    act(() => streamOptions().onSessionStarted('session-3'))
    act(() => streamOptions().onError('boom', 'ERR_INTERNAL', true))

    expect(mockDraft.saveDraft).not.toHaveBeenCalledWith('写第三章')
    expect(lastMessageListProps().messages?.some((m) => m.content === '写第三章')).toBe(true)
  })

  it.each([
    ['quota remains', { used: 9, limit: 10 }],
    ['Pro (limit -1)', { used: 999, limit: -1 }],
  ])('lets the author send when %s', async (_label, usage) => {
    mockQuota.value = { ai_conversations: { ...usage, reset_at: null } }
    render(<ChatPanel />)
    await waitFor(() => expect(testQueryClient.getQueryData(['subscription-quota', 'test-user'])).toBeDefined())
    await act(async () => {})

    expect(lastMessageInputProps().sendDisabled).toBe(false)
    expect(lastMessageInputProps().placeholder).toBeUndefined()
  })

  it('refreshes the quota pill when the server charges, finishes, fails or refunds a round', async () => {
    render(<ChatPanel />)
    await waitFor(() => expect(capturedUseAgentStream.options).not.toBeNull())
    const invalidate = vi.spyOn(testQueryClient, 'invalidateQueries')
    const expectQuotaInvalidated = () => {
      expect(invalidate).toHaveBeenCalledWith({ queryKey: ['subscription-quota', 'test-user'] })
      const quotaInvalidations = invalidate.mock.calls.filter(([filters]) => {
        const key = filters?.queryKey
        return Array.isArray(key) && (key[0] === 'subscription-quota' || key[0] === 'quota')
      })
      expect(quotaInvalidations).toEqual([[{ queryKey: ['subscription-quota', 'test-user'] }]])
      invalidate.mockClear()
    }

    act(() => streamOptions().onSessionStarted('session-9'))
    expectQuotaInvalidated()

    await act(async () => {
      await streamOptions().onComplete([{ type: 'content', id: 'c', content: '写好了' }])
    })
    expectQuotaInvalidated()

    act(() => streamOptions().onError('boom', 'ERR_INTERNAL', true))
    expectQuotaInvalidated()

    act(() => streamOptions().onQuotaRefunded('error'))
    expectQuotaInvalidated()
  })

  it('keeps the header on one line in a narrow right panel with a compact quota pill', async () => {
    render(<div style={{ width: 300 }}><ChatPanel /></div>)
    await waitFor(() => expect(screen.getByTestId('mock-quota-badge')).toBeInTheDocument())

    const titleGroup = screen.getByTestId('chat-panel-header-title')
    expect(titleGroup).toHaveClass('min-w-0')
    expect(titleGroup.firstElementChild).toHaveClass('min-w-0', 'truncate', 'whitespace-nowrap')
    expect(screen.getByTestId('chat-panel-header-actions')).toHaveClass('shrink-0')
    expect(screen.getByTestId('mock-quota-badge')).toHaveAttribute('data-compact', 'true')
  })

  it('asks for confirmation in an in-app dialog before undoing an AI edit', async () => {
    const nativeConfirm = vi.fn(() => true)
    vi.stubGlobal('confirm', nativeConfirm)
    mockRollback.mockResolvedValue({ snapshot_created: true })
    vi.mocked(getRecentMessages).mockResolvedValueOnce([
      { id: 'a-1', session_id: 'session-1', role: 'assistant', content: '改好了', created_at: '2026-10-08T10:01:00Z' },
    ] as never)
    render(<ChatPanel />)
    await waitFor(() => expect(lastMessageListProps()?.onUndo).toBeTypeOf('function'))
    const target = { fileId: 'file-1', beforeVersionNumber: 3, expectedAfterUpdatedAt: '2026-10-08T10:01:00Z' }

    act(() => lastMessageListProps().onUndo?.(target))
    const dialog = await screen.findByRole('dialog')
    expect(dialog).toHaveTextContent('撤销这次 AI 修改？正文会换回修改前的内容，现在的内容仍可在历史版本里找到。')
    expect(nativeConfirm).not.toHaveBeenCalled()

    // Cancelling leaves the text alone.
    fireEvent.click(screen.getByRole('button', { name: '取消' }))
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument())
    expect(mockRollback).not.toHaveBeenCalled()

    act(() => lastMessageListProps().onUndo?.(target))
    await screen.findByRole('dialog')
    await act(async () => {
      fireEvent.click(screen.getByRole('button', { name: '撤销' }))
    })
    expect(mockRollback).toHaveBeenCalledWith('file-1', 3, '2026-10-08T10:01:00Z', { chatMessageId: undefined, toolUseId: undefined })
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument())
    expect(mockProjectState.triggerEditorRefresh).toHaveBeenCalledWith('file-1')
    vi.unstubAllGlobals()
  })

  it('keeps a replacement card waiting until the later edit to the same file is undone, then undoes it by content', async () => {
    const { undoneEditKey } = await import('../../lib/undoneEdits')
    mockRollback.mockResolvedValue({ snapshot_created: true })
    const hash = 'c'.repeat(64)
    const replaceUndo = { before_version_number: 2, expected_after_updated_at: '2026-11-16T10:00:00.000001+00:00', expected_after_content_sha256: hash }
    const editUndo = { before_version_number: 3, expected_after_updated_at: '2026-11-16T10:00:00.000002+00:00' }
    vi.mocked(getRecentMessages).mockResolvedValueOnce([{
      id: 'a-1', session_id: 'session-1', role: 'assistant', content: '改好了', created_at: '2026-11-16T10:00:01Z', metadata: null,
      tool_calls: JSON.stringify([
        { id: 'wc-1', name: 'write_chapter', arguments: {}, status: 'success', result: { data: {
          id: 'ch-1', action: 'replaced', body_saved: true, mutation_applied: true, chapter: 1, undo: replaceUndo,
        } } },
        { id: 'ed-1', name: 'edit_file', arguments: {}, status: 'success', result: { data: { id: 'ch-1', undo: editUndo, details: [] } } },
      ]),
    }] as never)
    render(<ChatPanel />)
    const replaceTarget = { fileId: 'ch-1', beforeVersionNumber: 2, expectedAfterUpdatedAt: replaceUndo.expected_after_updated_at, expectedAfterContentSha256: hash }
    const editTarget = { fileId: 'ch-1', beforeVersionNumber: 3, expectedAfterUpdatedAt: editUndo.expected_after_updated_at }
    await waitFor(() => expect([...lastUndoBlocked()]).toEqual([undoneEditKey(replaceTarget)]))

    act(() => lastMessageListProps().onUndo?.(editTarget))
    await screen.findByRole('dialog')
    await act(async () => {
      fireEvent.click(screen.getByRole('button', { name: '撤销' }))
    })
    await waitFor(() => expect(lastUndoBlocked().size).toBe(0))

    act(() => lastMessageListProps().onUndo?.(replaceTarget))
    await screen.findByRole('dialog')
    await act(async () => {
      fireEvent.click(screen.getByRole('button', { name: '撤销' }))
    })
    expect(mockRollback).toHaveBeenLastCalledWith('ch-1', 2, replaceUndo.expected_after_updated_at, expect.objectContaining({
      expectedAfterContentSha256: hash,
    }))
  })

  it.each([
    ['is stale', 409, 'ERR_RESOURCE_CONFLICT', { reason: 'stale_write', file_id: 'ch-1' }, 'versions:undoStaleWrite'],
    ['lost the version it returns to', 404, 'ERR_VERSION_NOT_FOUND', undefined, 'versions:undoVersionGone'],
  ])('offers the earlier card again once the later card %s', async (_case, status, errorCode, details, message) => {
    const { undoneEditKey } = await import('../../lib/undoneEdits')
    const { ApiError } = await import('../../lib/apiClient')
    const hash = 'c'.repeat(64)
    const replaceUndo = { before_version_number: 2, expected_after_updated_at: '2026-11-16T10:00:00.000001+00:00', expected_after_content_sha256: hash }
    const editUndo = { before_version_number: 3, expected_after_updated_at: '2026-11-16T10:00:00.000002+00:00' }
    // The later edit was undone where its card was not recorded, so after a reload it still looks in place.
    vi.mocked(getRecentMessages).mockResolvedValueOnce([{
      id: 'a-1', session_id: 'session-1', role: 'assistant', content: '改好了', created_at: '2026-11-16T10:00:01Z', metadata: null,
      tool_calls: JSON.stringify([
        { id: 'wc-1', name: 'write_chapter', arguments: {}, status: 'success', result: { data: {
          id: 'ch-1', action: 'replaced', body_saved: true, mutation_applied: true, chapter: 1, undo: replaceUndo,
        } } },
        { id: 'ed-1', name: 'edit_file', arguments: {}, status: 'success', result: { data: { id: 'ch-1', undo: editUndo, details: [] } } },
      ]),
    }] as never)
    mockRollback.mockRejectedValueOnce(new ApiError(status, errorCode, details))
    render(<ChatPanel />)
    const replaceTarget = { fileId: 'ch-1', beforeVersionNumber: 2, expectedAfterUpdatedAt: replaceUndo.expected_after_updated_at, expectedAfterContentSha256: hash }
    const editTarget = { fileId: 'ch-1', beforeVersionNumber: 3, expectedAfterUpdatedAt: editUndo.expected_after_updated_at }
    await waitFor(() => expect([...lastUndoBlocked()]).toEqual([undoneEditKey(replaceTarget)]))

    act(() => lastMessageListProps().onUndo?.(editTarget))
    await screen.findByRole('dialog')
    await act(async () => {
      fireEvent.click(screen.getByRole('button', { name: '撤销' }))
    })
    expect(toast.error).toHaveBeenCalledExactlyOnceWith(message)
    expect(mockProjectState.triggerEditorRefresh).not.toHaveBeenCalled()
    // The server decides the earlier undo (by token or content); the chat no longer holds it back.
    await waitFor(() => expect(lastUndoBlocked().size).toBe(0))
  })

  it('points to the version history when the file changed after the AI edit, instead of 请刷新后重试', async () => {
    const { ApiError } = await import('../../lib/apiClient')
    mockRollback.mockRejectedValue(new ApiError(409, 'ERR_RESOURCE_CONFLICT', {
      reason: 'stale_write', file_id: 'file-1',
      current_updated_at: '2026-10-08T10:05:00+00:00', base_updated_at: '2026-10-08T10:01:00+00:00',
    }))
    vi.mocked(getRecentMessages).mockResolvedValueOnce([
      { id: 'a-1', session_id: 'session-1', role: 'assistant', content: '改好了', created_at: '2026-10-08T10:01:00Z' },
    ] as never)
    render(<ChatPanel />)
    await waitFor(() => expect(lastMessageListProps()?.onUndo).toBeTypeOf('function'))
    act(() => lastMessageListProps().onUndo?.({ fileId: 'file-1', beforeVersionNumber: 3, expectedAfterUpdatedAt: '2026-10-08T10:01:00Z' }))
    await screen.findByRole('dialog')
    await act(async () => {
      fireEvent.click(screen.getByRole('button', { name: '撤销' }))
    })
    expect(toast.error).toHaveBeenCalledWith('versions:undoStaleWrite')
    expect(toast.error).toHaveBeenCalledTimes(1)
    // Nothing was undone: the editor keeps the newer text and the card is not marked undone.
    expect(mockProjectState.triggerEditorRefresh).not.toHaveBeenCalled()
  })

  it('does not reload the project list when a round completes, even under a default name', async () => {
    // refreshProjects flips ProjectContext.loading, and ProjectEditor then swaps
    // the whole workspace (this panel included) for a page loader.
    mockProjectState.currentProject = { id: 'project-1', name: '我的短篇' }
    render(<ChatPanel />)
    await waitFor(() => expect(capturedUseAgentStream.options).not.toBeNull())

    await act(async () => {
      await streamOptions().onComplete([{ type: 'content', id: 'c', content: '大纲好了' }])
    })

    expect(mockProjectState.refreshProjects).not.toHaveBeenCalled()
    expect(mockProjectState.refreshProject).not.toHaveBeenCalled()
  })

  it('re-reads only the renamed project when update_project reports a rename', async () => {
    mockProjectState.currentProject = { id: 'project-1', name: '我的短篇' }
    render(<ChatPanel />)
    await waitFor(() => expect(capturedUseAgentStream.options).not.toBeNull())

    const deps = mockGetStreamCallbacks.mock.calls.at(-1)?.[0]
    expect(deps?.onProjectRenamed).toBeTypeOf('function')
    act(() => deps?.onProjectRenamed?.('project-1'))

    expect(mockProjectState.refreshProject).toHaveBeenCalledTimes(1)
    expect(mockProjectState.refreshProject).toHaveBeenCalledWith('project-1')
    expect(mockProjectState.refreshProjects).not.toHaveBeenCalled()
  })
  it('waits for first-work status and suppresses every automatic suggestion for static work', async () => {
    let resolve!: (value: typeof inactiveFirstWork) => void
    mockFirstWork.get.mockReturnValue(new Promise(yes => { resolve = yes }))
    render(<ChatPanel />)
    await waitFor(() => expect(getRecentMessages).toHaveBeenCalled())
    expect(fetchSuggestions).not.toHaveBeenCalled()
    expect(mockStartStream).not.toHaveBeenCalled()
    await act(async () => resolve({ ...inactiveFirstWork, status: 'created', project_id: 'project-1', file_id: 'first-file', available: true, static_guidance: true } as typeof inactiveFirstWork))
    await new Promise(resolve => setTimeout(resolve, 650))
    expect(fetchSuggestions).not.toHaveBeenCalled()
    expect(mockStartStream).not.toHaveBeenCalled()
    expect(screen.getByTestId('mock-message-input')).toBeInTheDocument()
  })

  it('sends the idea the author typed on the dashboard for the first work once, as its first message', async () => {
    mockFirstWork.get.mockResolvedValue({ ...inactiveFirstWork, status: 'created', project_id: 'project-1', file_id: 'first-file', available: true, static_guidance: true })
    localStorage.setItem('zenstory_inspiration_project-1', JSON.stringify({ content: '灯塔守夜人捡到一封寄给未来的信', timestamp: Date.now() }))
    render(<ChatPanel />)
    await waitFor(() => expect(mockStartStream).toHaveBeenCalledTimes(1), { timeout: 2000 })
    const request = mockStartStream.mock.calls[0][0] as { message: string; metadata: Record<string, unknown> }
    expect(request.message).toBe('灯塔守夜人捡到一封寄给未来的信')
    expect(request.metadata.entry).toBe('dashboard_idea')
    expect(localStorage.getItem('zenstory_inspiration_project-1')).toBeNull()
    expect(fetchSuggestions).not.toHaveBeenCalled()
    await new Promise(resolve => setTimeout(resolve, 650))
    expect(mockStartStream).toHaveBeenCalledTimes(1)
  })

  it('never sends an expired idea in the first work', async () => {
    mockFirstWork.get.mockResolvedValue({ ...inactiveFirstWork, status: 'created', project_id: 'project-1', file_id: 'first-file', available: true, static_guidance: true })
    localStorage.setItem('zenstory_inspiration_project-1', JSON.stringify({ content: 'an idea from long ago', timestamp: Date.now() - 6 * 60 * 1000 }))
    render(<ChatPanel />)
    await waitFor(() => expect(lastMessageInputProps().disabled).toBe(false))
    await new Promise(resolve => setTimeout(resolve, 650))
    expect(mockStartStream).not.toHaveBeenCalled()
    expect(localStorage.getItem('zenstory_inspiration_project-1')).toBeNull()
  })

  it('keeps suggestions disabled if the original first manuscript was deleted', async () => {
    mockFirstWork.get.mockResolvedValue({ ...inactiveFirstWork, status: 'created', project_id: 'project-1', file_id: 'deleted', available: false, static_guidance: true })
    render(<ChatPanel />)
    await waitFor(() => expect(getRecentMessages).toHaveBeenCalled())
    await act(async () => { await Promise.resolve(); await Promise.resolve() })
    expect(fetchSuggestions).not.toHaveBeenCalled()
  })

  it('fails closed on unknown first-work status without disabling manual chat drafting', async () => {
    mockFirstWork.get.mockRejectedValue(new Error('status unavailable'))
    render(<ChatPanel />)
    await waitFor(() => expect(getRecentMessages).toHaveBeenCalled())
    await waitFor(() => expect(lastMessageInputProps().disabled).toBe(false))
    expect(fetchSuggestions).not.toHaveBeenCalled()
    expect(mockStartStream).not.toHaveBeenCalled()
  })

  it('still sends a fresh dashboard idea when first-work status cannot be read', async () => {
    mockFirstWork.get.mockRejectedValue(new Error('status unavailable'))
    localStorage.setItem('zenstory_inspiration_project-1', JSON.stringify({ content: '灯塔守夜人捡到一封寄给未来的信', timestamp: Date.now() }))
    render(<ChatPanel />)
    await waitFor(() => expect(mockStartStream).toHaveBeenCalledTimes(1), { timeout: 2000 })
    const request = mockStartStream.mock.calls[0][0] as { message: string; metadata: Record<string, unknown> }
    expect(request.message).toBe('灯塔守夜人捡到一封寄给未来的信')
    expect(request.metadata.entry).toBe('dashboard_idea')
    expect(localStorage.getItem('zenstory_inspiration_project-1')).toBeNull()
  })

  it('waits for accepted AI evidence before ending static guidance', async () => {
    const state = { ...inactiveFirstWork, status: 'created', project_id: 'project-1', file_id: 'first-file', available: true, static_guidance: true }
    mockFirstWork.get.mockResolvedValue(state)
    render(<ChatPanel />)
    await waitFor(() => expect(lastMessageInputProps().disabled).toBe(false))
    await act(async () => { await lastMessageInputProps().onSend('My explicit request', []) })
    expect(mockStartStream).toHaveBeenCalledTimes(1)
    expect(fetchSuggestions).not.toHaveBeenCalled()
    expect(testQueryClient.getQueryData(['workspace-first-work', 'test-user'])).toMatchObject({ static_guidance: true })
    mockFirstWork.get.mockResolvedValue({ ...state, static_guidance: false, first_ai_requested_at: 'accepted' })
    await act(async () => { (capturedUseAgentStream.options!.onSessionStarted as (id: string) => void)('accepted-session') })
    await waitFor(() => expect(testQueryClient.getQueryData(['workspace-first-work', 'test-user'])).toMatchObject({ static_guidance: false }))
    await new Promise(resolve => setTimeout(resolve, 650))
    expect(mockStartStream).toHaveBeenCalledTimes(1)
  })

})

describe("ChatPanel starter cards in a work's first chat", () => {
  type SentRequest = { message: string; metadata: Record<string, unknown> }
  const sent = (index = 0) => mockStartStream.mock.calls[index][0] as SentRequest

  beforeEach(() => {
    mockFirstWork.get.mockReset().mockResolvedValue(inactiveFirstWork)
    vi.clearAllMocks()
    sessionStorage.clear()
    capturedUseAgentStream.options = null
    mockStreamSnapshot.items = []
    mockAgentStreamState.isStreaming = false
    mockAgentStreamState.isThinking = false
    mockAgentStreamState.thinkingContent = ''
    mockAgentStreamState.error = null
    mockAgentStreamState.errorCode = null
    mockAgentStreamState.retryable = false
    localStorage.removeItem('zenstory_suggestions_cache_project-1')
    localStorage.removeItem('zenstory_inspiration_project-1')
    mockQuota.value = { ai_conversations: { used: 2, limit: 3, reset_at: null } }
    mockProjectState.currentProjectId = 'project-1'
    mockProjectState.selectedItem = null
    mockProjectState.currentProject = { id: 'project-1', name: '外卖小哥看见倒计时' }
    mockDraft.draft = ''
    mockDraft.saveDraft.mockReturnValue(true)
    mockProjectState.fileTreeVersion = 0
    mockGetProgress.mockReset().mockResolvedValue([])
  })

  const withProse = () => [{ project_id: 'project-1', written_units: 3, word_count: 9000, framework_ready: false }]

  it('offers manuscript requests when the work already has prose, and sends one exactly as shown', async () => {
    mockGetProgress.mockResolvedValue(withProse())
    render(<ChatPanel />)

    const cards = await screen.findByTestId('starter-cards')
    expect(cards).toHaveAttribute('data-variant', 'manuscript')
    expect(screen.queryByTestId('starter-send')).not.toBeInTheDocument()
    expect(fetchSuggestions).not.toHaveBeenCalled()
    expect(mockStartStream).not.toHaveBeenCalled()

    const review = screen.getByTestId('starter-manuscript-review')
    fireEvent.click(review)

    await waitFor(() => expect(mockStartStream).toHaveBeenCalledTimes(1))
    expect(sent().message).toBe(review.textContent)
    expect(sent().metadata.entry).toBe('starter_manuscript')
  })

  it('waits for the progress before choosing the cards, so the example never flashes for a manuscript', async () => {
    let resolveProgress: (value: unknown[]) => void = () => {}
    mockGetProgress.mockImplementation(() => new Promise((resolve) => { resolveProgress = resolve }) as never)
    render(<ChatPanel />)

    expect(await screen.findByTestId('starter-pending')).toBeInTheDocument()
    expect(screen.queryByTestId('starter-cards')).not.toBeInTheDocument()

    await act(async () => { resolveProgress(withProse()) })
    expect(await screen.findByTestId('starter-cards')).toHaveAttribute('data-variant', 'manuscript')
  })

  it('falls back to the example when the progress cannot be read', async () => {
    mockGetProgress.mockRejectedValue(new Error('offline'))
    render(<ChatPanel />)

    expect(await screen.findByTestId('starter-cards')).toHaveAttribute('data-variant', 'example')
  })

  it('switches to the manuscript requests after the author imports chapters in the open chat', async () => {
    render(<ChatPanel />)
    expect(await screen.findByTestId('starter-cards')).toHaveAttribute('data-variant', 'example')
    const callsBeforeImport = mockGetProgress.mock.calls.length

    mockGetProgress.mockResolvedValue(withProse())
    // The editor's import bumps the tree version. (The mocked project hook is not a context, so a
    // quota update stands in for the re-render the real provider would cause.)
    mockProjectState.fileTreeVersion = 1
    act(() => {
      testQueryClient.setQueryData(['subscription-quota', 'test-user'], { ai_conversations: { used: 1, limit: 3, reset_at: null } })
    })

    await waitFor(() => expect(screen.getByTestId('starter-cards')).toHaveAttribute('data-variant', 'manuscript'))
    expect(mockGetProgress.mock.calls.length).toBe(callsBeforeImport + 1)
    expect(mockStartStream).not.toHaveBeenCalled()
  })

  it('switches to the manuscript requests once the author saves prose typed under the example', async () => {
    render(<ChatPanel />)
    expect(await screen.findByTestId('starter-cards')).toHaveAttribute('data-variant', 'example')
    const callsBeforeSave = mockGetProgress.mock.calls.length

    mockGetProgress.mockResolvedValue(withProse())
    await act(async () => { notifyEditorContentSaved('project-1') })

    await waitFor(() => expect(screen.getByTestId('starter-cards')).toHaveAttribute('data-variant', 'manuscript'))
    expect(mockGetProgress.mock.calls.length).toBe(callsBeforeSave + 1)

    // The manuscript requests already show: further autosaves ask for nothing more.
    await act(async () => { notifyEditorContentSaved('project-1') })
    await act(async () => {})
    expect(mockGetProgress.mock.calls.length).toBe(callsBeforeSave + 1)
    expect(mockStartStream).not.toHaveBeenCalled()
  })

  it('shows the example after a short wait when the progress hangs, and still follows a late answer', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    try {
      let resolveProgress: (value: unknown[]) => void = () => {}
      mockGetProgress.mockImplementation(() => new Promise((resolve) => { resolveProgress = resolve }) as never)
      render(<ChatPanel />)
      expect(await screen.findByTestId('starter-pending')).toBeInTheDocument()

      await act(async () => { vi.advanceTimersByTime(1600) })
      expect(screen.getByTestId('starter-cards')).toHaveAttribute('data-variant', 'example')
      expect(screen.queryByTestId('starter-pending')).not.toBeInTheDocument()

      await act(async () => { resolveProgress(withProse()) })
      await waitFor(() => expect(screen.getByTestId('starter-cards')).toHaveAttribute('data-variant', 'manuscript'))
    } finally {
      vi.useRealTimers()
    }
  })

  it('reports which cards were seen and which manuscript request was sent', async () => {
    mockGetProgress.mockResolvedValue(withProse())
    render(<ChatPanel />)
    await screen.findByTestId('starter-cards')
    await waitFor(() => expect(screen.getByTestId('starter-quota').textContent).toContain('今天还能免费发 1 条'))

    expect(mockTrackEvent).toHaveBeenCalledWith('starter_viewed', expect.objectContaining({ project_id: 'project-1', variant: 'manuscript' }))
    fireEvent.click(screen.getByTestId('starter-manuscript-review'))
    expect(mockTrackEvent).toHaveBeenCalledWith('starter_sent', { project_id: 'project-1', variant: 'manuscript', kind: 'review' })
  })

  it("leaves the quota card to explain for a work with prose when today's messages are used up", async () => {
    mockQuota.value = { ai_conversations: { used: 3, limit: 3, reset_at: null } }
    mockGetProgress.mockResolvedValue(withProse())
    render(<ChatPanel />)

    await waitFor(() => expect(mockGetProgress).toHaveBeenCalled())
    await act(async () => {})
    expect(screen.queryByTestId('starter-cards')).not.toBeInTheDocument()
    expect(screen.queryByTestId('starter-pending')).not.toBeInTheDocument()
  })

  it('shows the cards instead of requesting suggestions, and sends the example exactly as shown', async () => {
    render(<ChatPanel />)

    await screen.findByTestId('starter-cards')
    expect(fetchSuggestions).not.toHaveBeenCalled()
    expect(mockStartStream).not.toHaveBeenCalled()
    expect(lastMessageInputProps().aiSuggestions).toEqual([])
    expect(lastMessageInputProps().suggestionDisplayState).toBe('ready')
    await waitFor(() => expect(screen.getByTestId('starter-quota').textContent).toContain('今天还能免费发 1 条'))

    const example = screen.getByTestId('starter-message-text').textContent
    fireEvent.click(screen.getByTestId('starter-send'))

    await waitFor(() => expect(mockStartStream).toHaveBeenCalledTimes(1))
    expect(sent().message).toBe(example)
    expect(sent().metadata.entry).toBe('starter_example')
  })

  it('puts the example in the input for editing without sending', async () => {
    render(<ChatPanel />)

    fireEvent.click(await screen.findByTestId('starter-edit'))

    expect(mockDraft.saveDraft).toHaveBeenCalledWith(screen.getByTestId('starter-message-text').textContent)
    expect(mockLayout.focusChatInput).toHaveBeenCalledTimes(1)
    expect(mockStartStream).not.toHaveBeenCalled()
  })

  it('lights up the starter cards briefly when the author is sent to the chat', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true })
    const layout = mockLayout as typeof mockLayout & { chatFocusRequest?: number }
    layout.chatFocusRequest = 0
    try {
      render(<ChatPanel />)
      await screen.findByTestId('starter-cards')
      const card = () => screen.getByTestId('starter-message-text').parentElement!
      expect(card()).not.toHaveAttribute('data-highlighted')

      // The empty editor's 「让 AI 帮你写开头」 asks the chat for focus. (The mocked layout hook is not
      // a context, so a quota update stands in for the re-render the real provider would cause.)
      layout.chatFocusRequest = 1
      act(() => {
        testQueryClient.setQueryData(['subscription-quota', 'test-user'], { ai_conversations: { used: 0, limit: 3, reset_at: null } })
      })
      await waitFor(() => expect(card()).toHaveAttribute('data-highlighted', 'true'))

      await act(async () => { vi.advanceTimersByTime(2000) })
      expect(card()).not.toHaveAttribute('data-highlighted')
    } finally {
      delete layout.chatFocusRequest
      vi.useRealTimers()
    }
  })

  it('tags the first typed message of a first chat as the first message', async () => {
    render(<ChatPanel />)
    await screen.findByTestId('starter-cards')

    await act(async () => { await lastMessageInputProps().onSend('想写个重生复仇的都市文', []) })

    await waitFor(() => expect(mockStartStream).toHaveBeenCalledTimes(1))
    expect(sent().message).toBe('想写个重生复仇的都市文')
    expect(sent().metadata.entry).toBe('first_message')
  })

  it('keeps suggestions and plain typed messages for a chat with earlier turns', async () => {
    withEarlierTurn()
    render(<ChatPanel />)

    await waitFor(() => expect(fetchSuggestions).toHaveBeenCalledTimes(1))
    expect(screen.queryByTestId('starter-cards')).not.toBeInTheDocument()
    await act(async () => { await lastMessageInputProps().onSend('接着写第二章', []) })
    await waitFor(() => expect(mockStartStream).toHaveBeenCalledTimes(1))
    expect(sent().metadata.entry).toBeUndefined()
  })

  it("leaves the quota card to explain when today's messages are used up", async () => {
    mockQuota.value = { ai_conversations: { used: 3, limit: 3, reset_at: null } }
    render(<ChatPanel />)

    await waitFor(() => expect(screen.getByTestId('message-list')).toBeInTheDocument())
    await waitFor(() => expect(lastMessageInputProps().suggestionDisplayState).toBe('ready'))
    expect(screen.queryByTestId('starter-cards')).not.toBeInTheDocument()
    expect(fetchSuggestions).not.toHaveBeenCalled()
  })

  it('keeps what the author already typed when the example goes into the input', async () => {
    mockDraft.draft = '主角是外卖员'
    render(<ChatPanel />)

    fireEvent.click(await screen.findByTestId('starter-edit'))

    expect(mockDraft.saveDraft).toHaveBeenCalledWith(`主角是外卖员\n${screen.getByTestId('starter-message-text').textContent}`)
    mockDraft.draft = ''
  })

  it('shows the cards when the only dashboard idea has expired (it will never be sent)', async () => {
    localStorage.setItem('zenstory_inspiration_project-1', JSON.stringify({
      content: '过期的想法', projectType: 'novel', timestamp: Date.now() - 10 * 60 * 1000,
    }))
    render(<ChatPanel />)

    expect(await screen.findByTestId('starter-cards')).toBeInTheDocument()
    expect(mockStartStream).not.toHaveBeenCalled()
  })

  it('disables 新对话 with an explanatory title on an already-empty idle chat and keeps starter cards intact', async () => {
    render(<ChatPanel />)
    await screen.findByTestId('starter-cards')

    const newChatBtn = screen.getByRole('button', { name: 'chat:panel.newSession' })
    expect(newChatBtn).toBeDisabled()
    expect(newChatBtn).toHaveAttribute('title', 'chat:panel.alreadyNewSession')
    fireEvent.click(newChatBtn)
    expect(createNewSession).not.toHaveBeenCalled()
    expect(screen.getByTestId('starter-cards')).toBeInTheDocument()
  })

  it('a chat with earlier turns starts a new session with 新对话 and keeps suggestions', async () => {
    withEarlierTurn()
    render(<ChatPanel />)
    await screen.findByTestId('mock-message-list')
    await waitFor(() => expect(fetchSuggestions).toHaveBeenCalledTimes(1))
    localStorage.removeItem('zenstory_suggestions_cache_project-1')

    const newChatBtn = screen.getByRole('button', { name: 'chat:panel.newSession' })
    expect(newChatBtn).toBeEnabled()
    fireEvent.click(newChatBtn)

    await waitFor(() => expect(createNewSession).toHaveBeenCalledTimes(1))
    await waitFor(() => expect(fetchSuggestions).toHaveBeenCalledTimes(2))
    expect(screen.queryByTestId('starter-cards')).not.toBeInTheDocument()
  })

  it('renders Jump-to-Latest outside the scrollable message-list with 44px mobile touch height', async () => {
    withEarlierTurn()
    render(<ChatPanel />)
    await screen.findByTestId('mock-message-list')

    const scroller = screen.getByTestId('message-list')
    Object.defineProperty(scroller, 'scrollHeight', { value: 1200, configurable: true })
    Object.defineProperty(scroller, 'clientHeight', { value: 400, configurable: true })
    Object.defineProperty(scroller, 'scrollTop', { value: 100, writable: true, configurable: true })
    fireEvent.scroll(scroller)

    const jumpBtn = await screen.findByRole('button', { name: 'chat:panel.jumpToLatest' })
    expect(scroller.contains(jumpBtn)).toBe(false)
    expect(jumpBtn.className).toContain('min-h-11')
  })

  it('exposes a horizontal separator role on the desktop input resize handle and hides it on mobile', async () => {
    const { rerender } = render(<ChatPanel />)
    await waitFor(() => expect(screen.getByTestId('message-list')).toBeInTheDocument())
    const separator = screen.getByRole('separator', { name: 'chat:panel.resizeHandle' })
    expect(separator).toHaveAttribute('aria-orientation', 'horizontal')

    mockLayout.isMobile = true
    try {
      rerender(nextChatPanel())
      await waitFor(() => {
        expect(screen.queryByRole('separator', { name: 'chat:panel.resizeHandle' })).not.toBeInTheDocument()
      })
    } finally {
      mockLayout.isMobile = false
    }
  })

  it('hydrates initial chat history from /bootstrap handoff without duplicate recent GET and loads older messages on click', async () => {
    const { workbenchBootstrapQueryKey } = await import('../../lib/workbenchBootstrap')
    const bootMessages = [
      {
        id: 'boot-msg-1',
        session_id: 'session-boot',
        role: 'user' as const,
        content: '从 bootstrap 带来的消息',
        created_at: '2026-11-26T08:00:00Z',
      },
    ]
    const seededClient = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    seededClient.setQueryData(workbenchBootstrapQueryKey('test-user', 'project-1'), {
      userId: 'test-user',
      projectId: 'project-1',
      requestedFileId: null,
      startedAt: Date.now(),
      promise: Promise.resolve({
        data: {
          project: { id: 'project-1', name: '测试作品' },
          files: [],
          initial_file: null,
          chat_session: {
            id: 'session-boot',
            user_id: 'test-user',
            project_id: 'project-1',
            title: 'AI 助手对话',
            is_active: true,
            message_count: 25,
            created_at: '2026-11-26T07:00:00Z',
            updated_at: '2026-11-26T08:00:00Z',
          },
          recent_messages: bootMessages,
          has_more_messages: true,
        },
        usedFallback: false,
        fileTreeReady: true,
        chatReady: true,
      }),
      fileTreeConsumed: false,
      chatConsumed: false,
    })

    rtlRender(<QueryClientProvider client={seededClient}><ChatPanel /></QueryClientProvider>)

    const loadEarlierBtn = await screen.findByTestId('chat-load-earlier-messages')
    expect(loadEarlierBtn).toBeInTheDocument()
    // Zero duplicate GET /chat/session/project-1/recent calls on initial boot!
    expect(vi.mocked(getRecentMessages)).not.toHaveBeenCalled()

    const expandedHistory = Array.from({ length: 35 }, (_, index) => ({
      id: `older-msg-${index}`,
      session_id: 'session-boot',
      role: 'user' as const,
      content: `更早的对话消息 ${index}`,
      created_at: `2026-11-26T07:${String(index).padStart(2, '0')}:00Z`,
    }))
    vi.mocked(getRecentMessages).mockResolvedValueOnce(expandedHistory as never)

    fireEvent.click(loadEarlierBtn)

    await waitFor(() => {
      expect(vi.mocked(getRecentMessages)).toHaveBeenCalledTimes(1)
      expect(vi.mocked(getRecentMessages)).toHaveBeenCalledWith('project-1', 51, { beforeId: 'boot-msg-1' })
    })
    await waitFor(() => {
      const lastProps = mockMessageList.mock.calls.at(-1)?.[0] as { messages?: Array<{ id: string }> }
      expect(lastProps.messages).toHaveLength(36)
      expect(lastProps.messages?.[0]?.id).toBe('older-msg-0')
      expect(lastProps.messages?.[35]?.id).toBe('boot-msg-1')
    })
    // Exactly 35 older messages returned (< 36), so button disappears cleanly with no spurious extra page.
    await waitFor(() => {
      expect(screen.queryByTestId('chat-load-earlier-messages')).not.toBeInTheDocument()
    })
  })

  it('disables Load earlier messages while streaming so active/optimistic messages cannot be clobbered', async () => {
    const { workbenchBootstrapQueryKey } = await import('../../lib/workbenchBootstrap')
    const seededClient = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    seededClient.setQueryData(workbenchBootstrapQueryKey('test-user', 'project-1'), {
      userId: 'test-user',
      projectId: 'project-1',
      requestedFileId: null,
      startedAt: Date.now(),
      promise: Promise.resolve({
        data: {
          project: { id: 'project-1', name: '测试作品' },
          files: [],
          initial_file: null,
          chat_session: null,
          recent_messages: [
            {
              id: 'boot-msg-1',
              session_id: 'session-boot',
              role: 'user' as const,
              content: '已有消息',
              created_at: '2026-11-26T08:00:00Z',
            },
          ],
          has_more_messages: true,
        },
        usedFallback: false,
        fileTreeReady: true,
        chatReady: true,
        initialFileStatus: 'missing',
      }),
      settled: true,
      fileTreeConsumed: false,
      chatConsumed: false,
    })

    mockAgentStreamState.isStreaming = true
    try {
      rtlRender(<QueryClientProvider client={seededClient}><ChatPanel /></QueryClientProvider>)

      const loadEarlierBtn = await screen.findByTestId('chat-load-earlier-messages')
      expect(loadEarlierBtn).toBeDisabled()
      fireEvent.click(loadEarlierBtn)
      await new Promise((resolve) => setTimeout(resolve, 20))
      expect(vi.mocked(getRecentMessages)).not.toHaveBeenCalled()
    } finally {
      mockAgentStreamState.isStreaming = false
    }
  })

  it('invalidates an in-flight Load earlier messages request when startRound sends a new message (P1-2)', async () => {
    const { workbenchBootstrapQueryKey } = await import('../../lib/workbenchBootstrap')
    const seededClient = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    seededClient.setQueryData(workbenchBootstrapQueryKey('test-user', 'project-1'), {
      userId: 'test-user',
      projectId: 'project-1',
      requestedFileId: null,
      startedAt: Date.now(),
      promise: Promise.resolve({
        data: {
          project: { id: 'project-1', name: '测试作品' },
          files: [],
          initial_file: null,
          chat_session: null,
          recent_messages: [
            {
              id: 'boot-msg-1',
              session_id: 'session-boot',
              role: 'assistant' as const,
              content: '已有最新回复',
              created_at: '2026-11-26T08:00:00Z',
            },
          ],
          has_more_messages: true,
        },
        usedFallback: false,
        fileTreeReady: true,
        chatReady: true,
        initialFileStatus: 'missing',
      }),
      settled: true,
      fileTreeConsumed: false,
      chatConsumed: false,
    })

    let resolveOlder!: (messages: unknown[]) => void
    vi.mocked(getRecentMessages).mockImplementationOnce(
      () => new Promise((resolve) => { resolveOlder = resolve }) as never,
    )

    rtlRender(<QueryClientProvider client={seededClient}><ChatPanel /></QueryClientProvider>)

    const loadEarlierBtn = await screen.findByTestId('chat-load-earlier-messages')
    fireEvent.click(loadEarlierBtn)

    await waitFor(() => {
      expect(vi.mocked(getRecentMessages)).toHaveBeenCalledWith('project-1', 51, { beforeId: 'boot-msg-1' })
    })

    // User sends a new message while Load earlier messages is still in flight; startRound runs
    // and sendLockRef clears after setTimeout(0) (simulating a fast round completion/error).
    await act(async () => {
      await lastMessageInputProps().onSend('刚发出的新指令', [])
      await new Promise((resolve) => setTimeout(resolve, 10))
    })

    await waitFor(() => {
      const props = mockMessageList.mock.calls.at(-1)?.[0] as { messages?: Array<{ content: string }> }
      expect(props.messages?.map((m) => m.content)).toEqual(['已有最新回复', '刚发出的新指令'])
    })

    // Stale in-flight Load earlier response finally resolves without the new user message -> MUST be ignored!
    await act(async () => {
      resolveOlder([
        {
          id: 'older-msg-0',
          session_id: 'session-boot',
          role: 'user',
          content: '更早的旧消息',
          created_at: '2026-11-26T07:00:00Z',
        },
        {
          id: 'boot-msg-1',
          session_id: 'session-boot',
          role: 'assistant',
          content: '已有最新回复',
          created_at: '2026-11-26T08:00:00Z',
        },
      ])
      await Promise.resolve()
    })

    const afterLateProps = mockMessageList.mock.calls.at(-1)?.[0] as { messages?: Array<{ content: string }> }
    expect(afterLateProps.messages?.map((m) => m.content)).toEqual(['已有最新回复', '刚发出的新指令'])

    // Subsequent click on Load earlier messages merges older history by prepending while preserving the new user message!
    vi.mocked(getRecentMessages).mockResolvedValueOnce([
      {
        id: 'older-msg-0',
        session_id: 'session-boot',
        role: 'user',
        content: '更早的旧消息',
        created_at: '2026-11-26T07:00:00Z',
      },
      {
        id: 'boot-msg-1',
        session_id: 'session-boot',
        role: 'assistant',
        content: '已有最新回复',
        created_at: '2026-11-26T08:00:00Z',
      },
    ] as never)

    fireEvent.click(screen.getByTestId('chat-load-earlier-messages'))

    await waitFor(() => {
      const mergedProps = mockMessageList.mock.calls.at(-1)?.[0] as { messages?: Array<{ content: string }> }
      expect(mergedProps.messages?.map((m) => m.content)).toEqual([
        '更早的旧消息',
        '已有最新回复',
        '刚发出的新指令',
      ])
    })
  })

  it('clears currentAgentSessionIdRef when switching to a session-less project so backend message hydration does not filter by the previous project session', async () => {
    const { workbenchBootstrapQueryKey } = await import('../../lib/workbenchBootstrap')
    testQueryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } })
    testQueryClient.setQueryData(workbenchBootstrapQueryKey('test-user', 'project-1'), {
      userId: 'test-user',
      projectId: 'project-1',
      requestedFileId: null,
      startedAt: Date.now(),
      promise: Promise.resolve({
        data: {
          project: { id: 'project-1', name: '有会话作品' },
          files: [],
          initial_file: null,
          chat_session: {
            id: 'session-project-1',
            user_id: 'test-user',
            project_id: 'project-1',
            title: 'AI 助手对话',
            is_active: true,
            message_count: 1,
            created_at: '2026-11-26T07:00:00Z',
            updated_at: '2026-11-26T08:00:00Z',
          },
          recent_messages: [
            {
              id: 'p1-msg-1',
              session_id: 'session-project-1',
              role: 'assistant' as const,
              content: '项目1历史',
              created_at: '2026-11-26T08:00:00Z',
            },
          ],
          has_more_messages: false,
        },
        usedFallback: false,
        fileTreeReady: true,
        chatReady: true,
        initialFileStatus: 'missing',
      }),
      settled: true,
      fileTreeConsumed: false,
      chatConsumed: false,
    })

    const { rerender } = rtlRender(nextChatPanel())
    await waitFor(() => {
      const props = mockMessageList.mock.calls.at(-1)?.[0] as { messages?: Array<{ id: string }> }
      expect(props.messages?.map((m) => m.id)).toEqual(['p1-msg-1'])
    })

    // Switch to project-2 which has NO chat_session yet
    testQueryClient.setQueryData(workbenchBootstrapQueryKey('test-user', 'project-2'), {
      userId: 'test-user',
      projectId: 'project-2',
      requestedFileId: null,
      startedAt: Date.now(),
      promise: Promise.resolve({
        data: {
          project: { id: 'project-2', name: '空白新作品' },
          files: [],
          initial_file: null,
          chat_session: null,
          recent_messages: [],
          has_more_messages: false,
        },
        usedFallback: false,
        fileTreeReady: true,
        chatReady: true,
        initialFileStatus: 'missing',
      }),
      settled: true,
      fileTreeConsumed: false,
      chatConsumed: false,
    })

    mockProjectState.currentProjectId = 'project-2'
    mockProjectState.currentProject = { id: 'project-2', name: '空白新作品' }
    rerender(nextChatPanel())

    await waitFor(() => {
      expect(capturedUseAgentStream.options).not.toBeNull()
    })

    vi.mocked(getRecentMessages).mockResolvedValueOnce([
      {
        id: 'p2-backend-assistant',
        session_id: 'session-project-2',
        role: 'assistant',
        content: '项目2首条回复',
        tool_calls: null,
        metadata: null,
        created_at: '2026-11-26T09:00:00Z',
      },
    ] as never)

    await act(async () => {
      const options = capturedUseAgentStream.options as {
        onComplete?: (segments: unknown[]) => Promise<void>
      }
      await options.onComplete?.([{ type: 'content', id: 'seg-1', content: '项目2首条回复' }])
    })

    await waitFor(() => {
      const props = mockMessageList.mock.calls.at(-1)?.[0] as {
        messages?: Array<{ backendMessageId?: string; content: string }>
      }
      expect(props.messages?.at(-1)?.backendMessageId).toBe('p2-backend-assistant')
    })
  })
})

describe('mergeEarlierHistoryMessages', () => {
  const makeMsg = (
    id: string,
    iso: string,
    overrides: Partial<Message> = {},
  ): Message => ({
    id,
    role: 'user',
    content: id,
    timestamp: new Date(iso),
    ...overrides,
  })

  it('prepends strictly earlier messages anchored to currentMessages[0]', () => {
    const current = [
      makeMsg('m3', '2026-11-26T08:03:00Z', { backendMessageId: 'm3' }),
      makeMsg('m4', '2026-11-26T08:04:00Z', { backendMessageId: 'm4' }),
    ]
    const fetched = [
      makeMsg('m1', '2026-11-26T08:01:00Z', { backendMessageId: 'm1' }),
      makeMsg('m2', '2026-11-26T08:02:00Z', { backendMessageId: 'm2' }),
      makeMsg('m3', '2026-11-26T08:03:00Z', { backendMessageId: 'm3' }),
      makeMsg('m4', '2026-11-26T08:04:00Z', { backendMessageId: 'm4' }),
    ]

    const merged = mergeEarlierHistoryMessages(fetched, current)
    expect(merged.map((m) => m.id)).toEqual(['m1', 'm2', 'm3', 'm4'])
  })

  it('matches currentMessages[0] via backendMessageId when local id differs', () => {
    const current = [
      makeMsg('local-ai-1', '2026-11-26T08:03:00Z', { role: 'assistant', backendMessageId: 'db-3' }),
      makeMsg('user-opt-4', '2026-11-26T08:04:00Z'),
    ]
    const fetched = [
      makeMsg('db-1', '2026-11-26T08:01:00Z', { backendMessageId: 'db-1' }),
      makeMsg('db-2', '2026-11-26T08:02:00Z', { backendMessageId: 'db-2' }),
      makeMsg('db-3', '2026-11-26T08:03:00Z', { role: 'assistant', backendMessageId: 'db-3' }),
    ]

    const merged = mergeEarlierHistoryMessages(fetched, current)
    expect(merged.map((m) => m.id)).toEqual(['db-1', 'db-2', 'local-ai-1', 'user-opt-4'])
  })

  it('returns currentMessages unchanged when >35 new messages push currentMessages[0] outside the fetched window', () => {
    const current = [
      makeMsg('m1', '2026-11-26T08:01:00Z', { backendMessageId: 'm1' }),
      makeMsg('user-opt-40', '2026-11-26T08:40:00Z'),
      makeMsg('local-ai-41', '2026-11-26T08:41:00Z', { role: 'assistant', backendMessageId: 'db-41' }),
    ]
    // Fetched window (e.g. last 50) no longer contains m1; it starts at db-40 (which has a different ID from user-opt-40)
    // and overlaps at db-41. Must NOT slice at db-41 and prepend db-40 ahead of m1!
    const fetched = [
      makeMsg('db-40', '2026-11-26T08:40:00Z', { backendMessageId: 'db-40' }),
      makeMsg('db-41', '2026-11-26T08:41:00Z', { role: 'assistant', backendMessageId: 'db-41' }),
    ]

    const merged = mergeEarlierHistoryMessages(fetched, current)
    expect(merged).toBe(current)
    expect(merged.map((m) => m.id)).toEqual(['m1', 'user-opt-40', 'local-ai-41'])
  })

  it('returns currentMessages unchanged when fetchedHistory has zero overlap and is not strictly older', () => {
    const current = [
      makeMsg('m1', '2026-11-26T08:01:00Z', { backendMessageId: 'm1' }),
      makeMsg('user-opt-55', '2026-11-26T08:55:00Z'),
    ]
    const fetchedNewer = [
      makeMsg('db-55', '2026-11-26T08:55:00Z', { backendMessageId: 'db-55' }),
      makeMsg('db-56', '2026-11-26T08:56:00Z', { backendMessageId: 'db-56' }),
    ]
    expect(mergeEarlierHistoryMessages(fetchedNewer, current)).toBe(current)

    const fetchedEqualTs = [
      makeMsg('db-eq', '2026-11-26T08:01:00Z', { backendMessageId: 'db-eq' }),
    ]
    expect(mergeEarlierHistoryMessages(fetchedEqualTs, current)).toBe(current)

    const fetchedInvalidTs = [
      makeMsg('db-bad', 'invalid-date', { backendMessageId: 'db-bad' }),
    ]
    expect(mergeEarlierHistoryMessages(fetchedInvalidTs, current)).toBe(current)
  })

  it('prepends disjoint fetchedHistory only when every fetched message is strictly older than currentMessages[0]', () => {
    const current = [
      makeMsg('user-opt-10', '2026-11-26T08:10:00Z'),
    ]
    const strictlyOlder = [
      makeMsg('db-1', '2026-11-26T08:01:00Z', { backendMessageId: 'db-1' }),
      makeMsg('db-2', '2026-11-26T08:02:00Z', { backendMessageId: 'db-2' }),
    ]

    const merged = mergeEarlierHistoryMessages(strictlyOlder, current)
    expect(merged.map((m) => m.id)).toEqual(['db-1', 'db-2', 'user-opt-10'])
  })

  it('handles empty currentMessages or empty fetchedHistory safely', () => {
    const sample = [makeMsg('m1', '2026-11-26T08:01:00Z')]
    expect(mergeEarlierHistoryMessages(sample, [])).toBe(sample)
    expect(mergeEarlierHistoryMessages([], sample)).toBe(sample)
  })
})
