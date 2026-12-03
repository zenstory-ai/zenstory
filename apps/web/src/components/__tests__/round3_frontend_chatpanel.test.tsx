/**
 * Round-3 回归（ChatPanel 侧）：
 *
 * #24 的另一半 —— ChatPanel.handleSteer 必须把失败**抛回**给 MessageInput。
 * 它此前把异常吞在内部只弹一句 toast，于是调用方以为「已送达」，
 * 同步清空输入框并把持久化草稿覆写成空串，用户输入彻底无法找回。
 */
import React from 'react'
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { act, render as rtlRender, screen, waitFor, fireEvent } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'

vi.mock('../../contexts/AuthContext', () => ({
  useAuth: () => ({ user: { id: 'test-user' } }),
}))
vi.mock('../../lib/firstWorkApi', async original => ({
  ...await original<typeof import('../../lib/firstWorkApi')>(),
  firstWorkApi: { get: vi.fn(async () => ({
    status: 'ineligible', project_id: null, file_id: null, available: false, static_guidance: false,
    opened_at: null, first_manual_write_at: null, first_ai_requested_at: null,
  })) },
}))

// ChatPanel reads the quota query (shared with QuotaBadge), so it needs a QueryClient.
const render = (ui: React.ReactElement) =>
  rtlRender(
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      {ui}
    </QueryClientProvider>,
  )

const mockAgentStreamState = vi.hoisted(() => ({
  isStreaming: false,
  sessionId: null as string | null,
}))
// ChatPanel is memoized: a test that flips the stream state calls notifyStream() so the
// mocked hook re-renders it, like the real hook's state update does.
const streamStore = vi.hoisted(() => ({ version: 0, listeners: new Set<() => void>() }))
function notifyStream() {
  streamStore.version += 1
  streamStore.listeners.forEach((listener) => listener())
}

const sendSteeringMessageMock = vi.hoisted(() => vi.fn())
const startStreamMock = vi.hoisted(() => vi.fn())
const rollbackMock = vi.hoisted(() => vi.fn())
const restoreMock = vi.hoisted(() => vi.fn())
const getVersionsMock = vi.hoisted(() => vi.fn())
const getRecentMessagesMock = vi.hoisted(() => vi.fn(async () => []))
const triggerFileTreeRefreshMock = vi.hoisted(() => vi.fn())
const triggerEditorRefreshMock = vi.hoisted(() => vi.fn())

const composerState = vi.hoisted(() => ({
  projectId: 'project-1',
  attachedFileIds: [] as string[],
  quotes: [] as Array<{ text: string; fileId: string; fileTitle: string }>,
  clearMaterials: vi.fn(),
  clearQuotes: vi.fn(),
}))
const draftMocks = vi.hoisted(() => ({
  draft: '',
  saveDraft: vi.fn(),
  clearDraft: vi.fn(),
  appendDraftForProject: vi.fn(() => true),
}))

const capturedMessageInputProps = vi.hoisted(() => ({
  props: null as Record<string, unknown> | null,
}))
const messageListMock = vi.hoisted(() => vi.fn())

vi.mock('react-i18next', () => ({
  useTranslation: () => ({
    t: (key: string) => key,
  }),
}))

vi.mock('../../contexts/ProjectContext', () => ({
  useProject: () => ({
    currentProjectId: composerState.projectId,
    selectedItem: null,
    triggerFileTreeRefresh: triggerFileTreeRefreshMock,
    triggerEditorRefresh: triggerEditorRefreshMock,
    setSelectedItem: vi.fn(),
    appendFileContent: vi.fn(),
    finishFileStreaming: vi.fn(),
    startFileStreaming: vi.fn(),
    streamingFileId: null,
  }),
}))

vi.mock('../../contexts/MobileLayoutContext', () => ({
  useMobileLayout: () => ({ isMobile: false }),
}))

vi.mock('../../contexts/MaterialAttachmentContext', () => ({
  useMaterialAttachment: () => ({
    attachedFileIds: composerState.attachedFileIds,
    attachedLibraryMaterials: [],
    clearMaterials: composerState.clearMaterials,
  }),
}))

vi.mock('../../contexts/TextQuoteContext', () => ({
  useTextQuote: () => ({ quotes: composerState.quotes, clearQuotes: composerState.clearQuotes }),
}))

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

vi.mock('../../hooks/useChatStreaming', () => ({
  useChatStreaming: () => ({
    streamRenderItems: [],
    clearStreamItems: vi.fn(),
    editProgress: null,
    setEditProgress: vi.fn(),
    aiSuggestions: [],
    setAiSuggestions: vi.fn(),
    isRefreshingSuggestions: false,
    setIsRefreshingSuggestions: vi.fn(),
    matchedSkills: [],
    setMatchedSkills: vi.fn(),
    getStreamCallbacks: vi.fn(() => streamCallbacks),
    clearIdleTimer: vi.fn(),
  }),
}))

const capturedAgentStreamOptions = vi.hoisted(() => ({
  options: null as Record<string, unknown> | null,
}))

vi.mock('../../hooks/useAgentStream', () => ({
  useAgentStream: (_projectId: string, options: Record<string, unknown>) => {
    capturedAgentStreamOptions.options = options
    return {
    _version: React.useSyncExternalStore(
      (listener: () => void) => {
        streamStore.listeners.add(listener)
        return () => streamStore.listeners.delete(listener)
      },
      () => streamStore.version,
    ),
    state: {},
    startStream: startStreamMock,
    stop: vi.fn(async () => {}),
    cancel: vi.fn(),
    reset: vi.fn(),
    isStreaming: mockAgentStreamState.isStreaming,
    isThinking: false,
    thinkingContent: '',
    error: null,
    errorCode: null,
    sessionId: mockAgentStreamState.sessionId,
    sendSteeringMessage: sendSteeringMessageMock,
    }
  },
}))

vi.mock('../../hooks/useDraftPersistence', () => ({
  useDraftPersistence: () => ({
    draft: draftMocks.draft,
    saveDraft: draftMocks.saveDraft,
    clearDraft: draftMocks.clearDraft,
  }),
  appendDraftForProject: draftMocks.appendDraftForProject,
}))

vi.mock('../../lib/chatApi', () => ({
  getRecentMessages: getRecentMessagesMock,
  createNewSession: vi.fn(async () => ({ id: 'session-1' })),
  submitMessageFeedback: vi.fn(),
}))

vi.mock('../../lib/agentApi', () => ({
  fetchSuggestions: vi.fn(async () => []),
  // The panel asks after loading history whether a round is still running: nothing is.
  fetchAgentRunStatus: vi.fn(async () => ({ state: 'idle', run: null })),
}))

vi.mock('../../lib/subscriptionApi', () => ({
  subscriptionApi: {
    getStatus: vi.fn(async () => ({ tier: "free" })),
    getQuota: vi.fn(async () => ({ ai_conversations: { used: 0, limit: 10, reset_at: null } })),
  },
  subscriptionQueryKeys: {
    status: () => ["subscription-status", "test-user"],
    quota: () => ['subscription-quota', 'test-user'],
    quotaLite: () => ['quota', 'test-user'],
  },
}))

vi.mock('../../lib/analytics', () => ({
  trackEvent: vi.fn(),
}))

vi.mock('../../lib/api', () => ({
  fileApi: {
    get: vi.fn(async () => ({ id: 'f', title: 't', content: '' })),
    restore: restoreMock,
  },
  fileVersionApi: {
    getVersions: getVersionsMock,
    rollback: rollbackMock,
  },
}))

const undoneEditsSeen = vi.hoisted(() => vi.fn<(undone: ReadonlySet<string>) => void>())
const lastUndoneEdits = (): ReadonlySet<string> => undoneEditsSeen.mock.lastCall?.[0] ?? new Set<string>()

vi.mock('../MessageList', async () => {
  const { UndoneEditsContext } = await import('../../lib/undoneEdits')
  return {
    MessageList: React.forwardRef((props: Record<string, unknown>, _ref) => {
      messageListMock(props)
      undoneEditsSeen(React.useContext(UndoneEditsContext))
      return <div data-testid="mock-message-list" />
    }),
  }
})

vi.mock('../MessageInput', () => ({
  MessageInput: (props: Record<string, unknown>) => {
    capturedMessageInputProps.props = props
    return <div data-testid="mock-message-input" />
  },
}))

vi.mock('../ToolResultCard', () => ({
  ToolResultCard: () => <div data-testid="mock-tool-result-card" />,
}))

vi.mock('../ProjectStatusDialog', () => ({
  ProjectStatusDialog: () => null,
}))

vi.mock('../subscription/QuotaBadge', () => ({
  QuotaBadge: () => <div data-testid="mock-quota-badge" />,
}))

vi.mock('../subscription/UpgradePromptModal', () => ({
  UpgradePromptModal: ({ open }: { open: boolean }) => (
    <div data-testid="mock-upgrade-modal" data-open={String(open)} />
  ),
}))

vi.mock('../../lib/toast', () => ({
  toast: {
    success: vi.fn(),
    error: vi.fn(),
  },
}))

import { ChatPanel } from '../ChatPanel'
import { toast } from '../../lib/toast'
import { ApiError } from '../../lib/apiClient'

async function renderAndGetSteer(): Promise<(message: string) => Promise<void>> {
  render(<ChatPanel />)
  await waitFor(() => {
    expect(screen.getByTestId('mock-message-input')).toBeInTheDocument()
  })
  const onSteer = capturedMessageInputProps.props?.onSteer as
    | ((message: string) => Promise<void>)
    | undefined
  expect(typeof onSteer).toBe('function')
  return onSteer!
}

async function renderAndGetUndo(): Promise<(target: {
  fileId: string
  beforeVersionNumber: number
  expectedAfterUpdatedAt: string
}) => Promise<void>> {
  getRecentMessagesMock.mockResolvedValueOnce([{
    id: 'assistant-message',
    role: 'assistant',
    content: 'ready',
    created_at: '2026-10-06T12:00:00.000Z',
    session_id: 'session-1',
  }])
  render(<ChatPanel />)
  await waitFor(() => {
    expect(screen.getByTestId('mock-message-list')).toBeInTheDocument()
  })
  const onUndo = (messageListMock.mock.lastCall?.[0] as Record<string, unknown> | undefined)?.onUndo
  expect(typeof onUndo).toBe('function')
  return onUndo as (target: {
    fileId: string
    beforeVersionNumber: number
    expectedAfterUpdatedAt: string
  }) => Promise<void>
}

/** Clicking undo opens the in-app confirm dialog; the rollback runs on its confirm button. */
async function undoAndConfirm(
  onUndo: (target: { fileId: string; beforeVersionNumber: number; expectedAfterUpdatedAt: string }) => unknown,
  target: { fileId: string; beforeVersionNumber: number; expectedAfterUpdatedAt: string },
) {
  act(() => {
    onUndo(target)
  })
  const confirmButton = await screen.findByRole('button', { name: 'chat:actions.undo' })
  await act(async () => {
    fireEvent.click(confirmButton)
  })
  await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument())
}

describe('round3 #24 ChatPanel.handleSteer 必须把失败抛回调用方', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    capturedMessageInputProps.props = null
    mockAgentStreamState.isStreaming = true
    mockAgentStreamState.sessionId = 'session-1'
    sendSteeringMessageMock.mockReset()
  })

  it('投递失败（非「本轮已收尾」）时既弹 toast 也向上抛出', async () => {
    sendSteeringMessageMock.mockRejectedValue(new Error('Request failed: 500'))
    const onSteer = await renderAndGetSteer()

    await expect(onSteer('把主角改名为林川')).rejects.toThrow('Request failed: 500')
    expect(vi.mocked(toast.error)).toHaveBeenCalledWith('chat:input.steerFailed')
    expect(vi.mocked(toast.success)).not.toHaveBeenCalled()
  })

  it('流已结束时也必须抛出，而不是静默 return（否则输入框照样被清空）', async () => {
    mockAgentStreamState.isStreaming = false
    const onSteer = await renderAndGetSteer()

    await expect(onSteer('补一句')).rejects.toThrow()
    expect(sendSteeringMessageMock).not.toHaveBeenCalled()
    expect(vi.mocked(toast.error)).toHaveBeenCalledWith('chat:input.steerFailed')
  })

  it('成功时正常 resolve 并提示已送达', async () => {
    sendSteeringMessageMock.mockResolvedValue(undefined)
    const onSteer = await renderAndGetSteer()

    await expect(onSteer('换个视角写')).resolves.toBeUndefined()
    expect(sendSteeringMessageMock).toHaveBeenCalledWith('换个视角写')
    expect(vi.mocked(toast.success)).toHaveBeenCalledWith('chat:input.steerSent')
  })

  it('canSteer 只在本轮流拿到 session 之后才为真', async () => {
    mockAgentStreamState.sessionId = null
    await renderAndGetSteer()
    expect(capturedMessageInputProps.props?.canSteer).toBe(false)
  })
})

describe('F-28 /agent/steer 404（本轮已收尾）退回一般发送', () => {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  const panel = () => (
    <QueryClientProvider client={client}>
      <ChatPanel />
    </QueryClientProvider>
  )

  beforeEach(() => {
    vi.clearAllMocks()
    capturedMessageInputProps.props = null
    mockAgentStreamState.isStreaming = true
    mockAgentStreamState.sessionId = 'session-1'
    sendSteeringMessageMock.mockReset()
  })

  async function steerThenFinishStream(error: unknown, text: string) {
    if (error) sendSteeringMessageMock.mockRejectedValue(error)
    else sendSteeringMessageMock.mockResolvedValue(undefined)
    const view = rtlRender(panel())
    await waitFor(() => expect(screen.getByTestId('mock-message-input')).toBeInTheDocument())
    const onSteer = capturedMessageInputProps.props?.onSteer as (message: string) => Promise<void>
    const result = onSteer(text).then(() => 'resolved', () => 'rejected')
    const settled = await result
    // 本轮还没结束：不能抢在它前面开新一轮。
    expect(startStreamMock).not.toHaveBeenCalled()
    mockAgentStreamState.isStreaming = false
    mockAgentStreamState.sessionId = null
    view.rerender(panel())
    await new Promise((resolve) => setTimeout(resolve, 0))
    view.rerender(panel())
    return settled
  }

  it('404：输入照常清空，本轮结束后作为下一条普通消息发送一次', async () => {
    const settled = await steerThenFinishStream(new ApiError(404, 'ERR_CHAT_SESSION_NOT_FOUND'), '结尾别大团圆')

    expect(settled).toBe('resolved')
    expect(vi.mocked(toast.error)).not.toHaveBeenCalled()
    expect(vi.mocked(toast.success)).toHaveBeenCalledWith('chat:input.steerSentAsNextMessage')
    await waitFor(() => expect(startStreamMock).toHaveBeenCalledTimes(1))
    expect(startStreamMock.mock.lastCall?.[0]).toEqual(expect.objectContaining({ message: '结尾别大团圆' }))
    expect(sendSteeringMessageMock).toHaveBeenCalledTimes(1)
  })

  it('其它失败（可能已入队）不退回发送，避免同一句话扣两次额度', async () => {
    const settled = await steerThenFinishStream(new ApiError(500, 'ERR_INTERNAL_SERVER_ERROR'), '换个视角')

    expect(settled).toBe('rejected')
    expect(vi.mocked(toast.error)).toHaveBeenCalledWith('chat:input.steerFailed')
    expect(startStreamMock).not.toHaveBeenCalled()
  })

  it('已送达的引导不会在本轮结束后再发一次', async () => {
    const settled = await steerThenFinishStream(null, '补一句')

    expect(settled).toBe('resolved')
    expect(startStreamMock).not.toHaveBeenCalled()
  })
})

describe('终止帧带回模型没看到的补充：提示并可放回输入框，不自动发送', () => {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  const panel = () => (
    <QueryClientProvider client={client}>
      <ChatPanel />
    </QueryClientProvider>
  )

  beforeEach(() => {
    vi.clearAllMocks()
    capturedMessageInputProps.props = null
    capturedAgentStreamOptions.options = null
    mockAgentStreamState.isStreaming = true
    mockAgentStreamState.sessionId = 'session-1'
    composerState.projectId = 'project-1'
    draftMocks.draft = ''
  })

  async function finishRoundWithUnseenSteering(texts: string[]) {
    getRecentMessagesMock.mockResolvedValueOnce([{
      id: 'assistant-message',
      role: 'assistant',
      content: '写好了',
      created_at: '2026-12-01T10:00:00.000Z',
      session_id: 'session-1',
    }])
    const view = rtlRender(panel())
    await waitFor(() => expect(screen.getByTestId('mock-message-list')).toBeInTheDocument())
    const onUnconsumedSteering = capturedAgentStreamOptions.options?.onUnconsumedSteering as
      | ((texts: string[]) => void)
      | undefined
    expect(typeof onUnconsumedSteering).toBe('function')
    act(() => onUnconsumedSteering!(texts))
    mockAgentStreamState.isStreaming = false
    mockAgentStreamState.sessionId = null
    act(() => notifyStream())
    view.rerender(panel())
    return view
  }

  it('shows the notice with the text after the round ends; put-back fills the input and sends nothing', async () => {
    await finishRoundWithUnseenSteering(['结尾别大团圆'])

    const note = await screen.findByTestId('chat-steering-unseen-note')
    expect(note).toHaveTextContent('结尾别大团圆')
    expect(note).toHaveTextContent('chat:input.steerUnseen')

    fireEvent.click(screen.getByTestId('chat-steering-unseen-return'))

    expect(draftMocks.saveDraft).toHaveBeenCalledWith('结尾别大团圆')
    expect(startStreamMock).not.toHaveBeenCalled()
    expect(sendSteeringMessageMock).not.toHaveBeenCalled()
    await waitFor(() => expect(screen.queryByTestId('chat-steering-unseen-note')).not.toBeInTheDocument())
  })

  it('appends to an existing draft instead of replacing it', async () => {
    draftMocks.draft = '下一章写雪夜'
    await finishRoundWithUnseenSteering(['结尾别大团圆'])

    fireEvent.click(await screen.findByTestId('chat-steering-unseen-return'))

    expect(draftMocks.saveDraft).toHaveBeenCalledWith('下一章写雪夜\n结尾别大团圆')
  })

  it('passes the put-back action to the message list for reloaded steering rows', async () => {
    rtlRender(panel())
    await waitFor(() => expect(screen.getByTestId('mock-message-input')).toBeInTheDocument())
    const props = messageListMock.mock.lastCall?.[0] as Record<string, unknown> | undefined
    expect(typeof props?.onReturnSteeringToInput).toBe('function')
  })
})

describe('F-28 退回发送只发这句话，不动输入框里的其它东西', () => {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  const panel = () => (
    <QueryClientProvider client={client}>
      <ChatPanel />
    </QueryClientProvider>
  )

  beforeEach(() => {
    vi.clearAllMocks()
    capturedMessageInputProps.props = null
    mockAgentStreamState.isStreaming = true
    mockAgentStreamState.sessionId = 'session-1'
    sendSteeringMessageMock.mockReset()
    sendSteeringMessageMock.mockRejectedValue(new ApiError(404, 'ERR_CHAT_SESSION_NOT_FOUND'))
    composerState.projectId = 'project-1'
    composerState.attachedFileIds = []
    composerState.quotes = []
    draftMocks.draft = ''
    draftMocks.appendDraftForProject.mockReturnValue(true)
  })

  async function steer404(text: string) {
    rtlRender(panel())
    await waitFor(() => expect(screen.getByTestId('mock-message-input')).toBeInTheDocument())
    const onSteer = capturedMessageInputProps.props?.onSteer as (message: string) => Promise<void>
    await expect(onSteer(text)).resolves.toBeUndefined()
  }

  async function finishStream() {
    mockAgentStreamState.isStreaming = false
    mockAgentStreamState.sessionId = null
    await act(async () => notifyStream())
  }

  it('等待期间新打的字和暂存的附件、引用都留在输入框，不随这句发出', async () => {
    await steer404('结尾别大团圆')
    // 本轮还在收尾时，作者接着打了下一句，又附上了文件和引用。
    draftMocks.draft = '下一章换个视角'
    composerState.attachedFileIds = ['file-a']
    composerState.quotes = [{ text: '雨还在下', fileId: 'file-a', fileTitle: '第一章' }]
    await act(async () => notifyStream())

    await finishStream()

    await waitFor(() => expect(startStreamMock).toHaveBeenCalledTimes(1))
    const request = startStreamMock.mock.lastCall?.[0] as { message: string; metadata: Record<string, unknown> }
    expect(request.message).toBe('结尾别大团圆')
    expect(request.metadata.attached_file_ids).toBeUndefined()
    expect(request.metadata.text_quotes).toBeUndefined()
    expect(draftMocks.clearDraft).not.toHaveBeenCalled()
    expect(draftMocks.saveDraft).not.toHaveBeenCalled()
  })

  it('作者在等待期间点了停止：不自动开新一轮，这句放回输入框', async () => {
    draftMocks.draft = '已经打的字'
    await steer404('结尾别大团圆')
    const onCancel = capturedMessageInputProps.props?.onCancel as () => void
    await act(async () => {
      onCancel()
    })

    await finishStream()

    await waitFor(() => expect(draftMocks.saveDraft).toHaveBeenCalledWith('已经打的字\n结尾别大团圆'))
    expect(startStreamMock).not.toHaveBeenCalled()
    expect(vi.mocked(toast.success)).toHaveBeenCalledWith('chat:input.steerReturnedToInput')
  })

  it('等待期间切换了作品：这句写回原作品的输入框，不丢', async () => {
    await steer404('结尾别大团圆')
    composerState.projectId = 'project-2'
    await act(async () => notifyStream())

    await finishStream()

    await waitFor(() => expect(draftMocks.appendDraftForProject).toHaveBeenCalledWith('project-1', '结尾别大团圆'))
    expect(startStreamMock).not.toHaveBeenCalled()
    expect(vi.mocked(toast.error)).not.toHaveBeenCalled()
  })
})

describe('ChatPanel.handleSendMessage 透传显式选择的技能', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    capturedMessageInputProps.props = null
    mockAgentStreamState.isStreaming = false
    mockAgentStreamState.sessionId = null
  })

  it('把 MessageInput 传来的技能 id 放进 selected_skill_ids', async () => {
    render(<ChatPanel />)
    await waitFor(() => {
      expect(screen.getByTestId('mock-message-input')).toBeInTheDocument()
    })
    const onSend = capturedMessageInputProps.props?.onSend as (
      message: string,
      selectedSkillIds?: string[],
    ) => Promise<void>

    await onSend('写下一章', ['skill-a', 'skill-b'])
    expect(startStreamMock).toHaveBeenLastCalledWith(
      expect.objectContaining({ message: '写下一章', selected_skill_ids: ['skill-a', 'skill-b'] }),
    )

    // A later send (next task): the same-tick double-send guard has been released.
    await new Promise((resolve) => setTimeout(resolve, 0))
    await onSend('不选技能', [])
    expect(startStreamMock.mock.lastCall?.[0].selected_skill_ids).toBeUndefined()
  })
})

describe('ChatPanel immutable edit undo', () => {
  const target = {
    fileId: 'file-immutable',
    beforeVersionNumber: 7,
    expectedAfterUpdatedAt: '2026-10-06T12:34:56.000Z',
  }

  beforeEach(() => {
    vi.clearAllMocks()
    messageListMock.mockClear()
    rollbackMock.mockReset()
    getVersionsMock.mockReset()
    vi.stubGlobal('confirm', vi.fn(() => true))
  })

  it('preserves immutable provenance while parsing persisted tool history', async () => {
    getRecentMessagesMock.mockResolvedValueOnce([{
      id: 'assistant-history',
      role: 'assistant',
      content: '',
      created_at: '2026-10-06T12:00:00.000Z',
      session_id: 'session-1',
      tool_calls: JSON.stringify([{
        id: 'tool-history',
        name: 'edit_file',
        arguments: {},
        status: 'success',
        result: {
          data: {
            id: target.fileId,
            details: [],
            undo: {
              before_version_number: target.beforeVersionNumber,
              expected_after_updated_at: target.expectedAfterUpdatedAt,
            },
          },
        },
      }]),
    }])

    render(<ChatPanel />)

    await waitFor(() => {
      const messages = (messageListMock.mock.lastCall?.[0] as Record<string, unknown> | undefined)?.messages as Array<{
        toolResults?: Array<{ result?: Record<string, unknown> }>
      }> | undefined
      expect(messages?.[0]?.toolResults?.[0]?.result).toEqual({
        data: {
          id: target.fileId,
          details: [],
          undo: {
            before_version_number: target.beforeVersionNumber,
            expected_after_updated_at: target.expectedAfterUpdatedAt,
          },
        },
      })
    })
  })

  it('posts the exact stored target and token without re-reading latest versions', async () => {
    rollbackMock.mockResolvedValue({
      success: true,
      snapshot_created: true,
      version_quota_exceeded: false,
    })
    const onUndo = await renderAndGetUndo()

    await undoAndConfirm(onUndo, target)

    expect(getVersionsMock).not.toHaveBeenCalled()
    expect(rollbackMock).toHaveBeenCalledWith(
      'file-immutable',
      7,
      '2026-10-06T12:34:56.000Z',
      { chatMessageId: undefined, toolUseId: undefined },
    )
    expect(triggerFileTreeRefreshMock).toHaveBeenCalledTimes(1)
    expect(triggerEditorRefreshMock).toHaveBeenCalledWith('file-immutable')
  })

  it('names the card it undid and shows that edit as undone once the undo succeeded', async () => {
    const { undoneEditKey } = await import('../../lib/undoneEdits')
    rollbackMock.mockResolvedValue({ success: true, snapshot_created: true, version_quota_exceeded: false, undo_recorded: true })
    const onUndo = await renderAndGetUndo()
    const fromCard = { ...target, chatMessageId: 'assistant-message', toolUseId: 'tool-edit-1' }
    expect(lastUndoneEdits().has(undoneEditKey(target))).toBe(false)

    await undoAndConfirm(onUndo, fromCard)

    expect(rollbackMock).toHaveBeenCalledWith('file-immutable', 7, '2026-10-06T12:34:56.000Z', {
      chatMessageId: 'assistant-message',
      toolUseId: 'tool-edit-1',
    })
    await waitFor(() => expect(lastUndoneEdits().has(undoneEditKey(target))).toBe(true))
  })

  it('confirms with the file-level undo message', async () => {
    const confirmMock = vi.fn(() => false)
    vi.stubGlobal('confirm', confirmMock)
    const onUndo = await renderAndGetUndo()

    act(() => {
      void onUndo(target)
    })

    // File rollback does not save the current text first, so the undo confirm
    // has its own copy and uses the in-app dialog.
    const dialog = await screen.findByRole('dialog')
    expect(dialog).toHaveTextContent('editor:versionHistory.confirmUndoAIEdit')
    expect(confirmMock).not.toHaveBeenCalled()

    fireEvent.click(screen.getByRole('button', { name: 'common:cancel' }))
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument())
    expect(rollbackMock).not.toHaveBeenCalled()
    expect(triggerEditorRefreshMock).not.toHaveBeenCalled()
  })

  it.each([
    {
      name: 'quota exhaustion',
      result: { success: true, snapshot_created: false, version_quota_exceeded: true },
      feedback: 'versions:quota.limitDescription',
      opensUpgrade: true,
    },
    {
      name: 'history omission',
      result: { success: true, snapshot_created: false, version_quota_exceeded: false },
      feedback: 'versions:rollbackHistoryNotSaved',
      opensUpgrade: false,
    },
  ])('refreshes restored content and reports $name', async ({ result, feedback, opensUpgrade }) => {
    rollbackMock.mockResolvedValue(result)
    const onUndo = await renderAndGetUndo()

    await undoAndConfirm(onUndo, target)

    expect(toast.error).toHaveBeenCalledWith(feedback)
    expect(triggerFileTreeRefreshMock).toHaveBeenCalledTimes(1)
    expect(triggerEditorRefreshMock).toHaveBeenCalledWith('file-immutable')
    await waitFor(() => {
      expect(screen.getAllByTestId('mock-upgrade-modal').at(-1)).toHaveAttribute(
        'data-open',
        String(opensUpgrade),
      )
    })
  })

  it('reports a stale-token conflict without success refresh', async () => {
    rollbackMock.mockRejectedValue(new ApiError(409, 'ERR_RESOURCE_CONFLICT'))
    const onUndo = await renderAndGetUndo()

    await undoAndConfirm(onUndo, target)

    expect(toast.error).toHaveBeenCalledTimes(1)
    expect(triggerFileTreeRefreshMock).not.toHaveBeenCalled()
    expect(triggerEditorRefreshMock).not.toHaveBeenCalled()
    // A rejected undo (the text changed after the edit) never shows the edit as undone.
    const { undoneEditKey } = await import('../../lib/undoneEdits')
    expect(lastUndoneEdits().has(undoneEditKey(target))).toBe(false)
  })

  it('restores a soft-deleted file from the chat card, clears removed fences, and propagates conflicts', async () => {
    composerState.projectId = 'project-1'
    const { isFileRemoved, notifyFileRemoved } = await import('../../lib/fileRemovalEvents')
    notifyFileRemoved('project-1', 'deleted-file-1')
    notifyFileRemoved('project-1', 'deleted-child-2')
    expect(isFileRemoved('project-1', 'deleted-file-1')).toBe(true)

    getRecentMessagesMock.mockResolvedValueOnce([{
      id: 'msg-1',
      role: 'assistant',
      content: '已删除',
      created_at: '2026-10-06T12:00:00.000Z',
      session_id: 'session-1',
      metadata: JSON.stringify({ display_events: [{ type: 'tool_call', tool_call_index: 0 }] }),
      tool_calls: JSON.stringify([{
        id: 'del-1',
        name: 'delete_file',
        arguments: { id: 'deleted-file-1' },
        status: 'success',
        result: { id: 'deleted-file-1', title: '废稿', restored: false },
      }]),
    }])

    restoreMock.mockReset()
    restoreMock.mockResolvedValueOnce({
      id: 'deleted-file-1',
      title: '废稿',
      restored: true,
      already_restored: false,
      restored_count: 2,
      file_ids: ['deleted-file-1', 'deleted-child-2'],
    })
    await renderAndGetUndo()
    await waitFor(() => {
      const msgs = (messageListMock.mock.lastCall?.[0] as { messages?: unknown[] } | undefined)?.messages
      expect(msgs?.length).toBe(1)
    })
    const onRestoreDeletion = messageListMock.mock.lastCall?.[0]?.onRestoreDeletion as (
      fileId: string,
      card?: { chatMessageId?: string; toolUseId?: string },
    ) => Promise<void>

    await act(async () => {
      await onRestoreDeletion('deleted-file-1', { chatMessageId: 'msg-1', toolUseId: 'del-1' })
    })
    expect(restoreMock).toHaveBeenCalledWith('deleted-file-1', { chatMessageId: 'msg-1', toolUseId: 'del-1' })
    expect(isFileRemoved('project-1', 'deleted-file-1')).toBe(false)
    expect(isFileRemoved('project-1', 'deleted-child-2')).toBe(false)
    const updatedMessages = (messageListMock.mock.lastCall?.[0] as {
      messages?: Array<{
        displayItems?: Array<{ toolCalls?: Array<{ result?: Record<string, unknown> }> }>
        toolResults?: Array<{ result?: Record<string, unknown> }>
      }>
    } | undefined)?.messages
    expect(updatedMessages?.[0]?.toolResults?.[0]?.result?.restored).toBe(true)
    expect(updatedMessages?.[0]?.displayItems?.[0]?.toolCalls?.[0]?.result?.restored).toBe(true)
    expect(triggerFileTreeRefreshMock).toHaveBeenCalledTimes(1)
    expect(toast.success).toHaveBeenCalledWith('chat:tool.deletionRestored')

    restoreMock.mockRejectedValueOnce(new ApiError(409, 'ERR_RESOURCE_CONFLICT'))
    await expect(
      act(async () => {
        await onRestoreDeletion('deleted-file-1', { chatMessageId: 'msg-1', toolUseId: 'del-1' })
      }),
    ).rejects.toThrow()
    expect(toast.error).toHaveBeenCalled()
  })
})
