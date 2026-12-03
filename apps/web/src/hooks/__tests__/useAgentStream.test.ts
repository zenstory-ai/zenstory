import { renderHook, act } from '@testing-library/react'
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { STOP_GRACE_MS, useAgentStream } from '../useAgentStream'
import { BACKGROUND_IDLE_CONFIRM_INTERVAL_MS, BACKGROUND_IDLE_CONFIRM_WINDOW_MS } from '../streaming/types'
import * as agentApi from '@/lib/agentApi'
import { AUTH_BEFORE_LOGOUT_EVENT } from '@/lib/apiClient'

// Mock agentApi
vi.mock('@/lib/agentApi', () => ({
  streamAgentRequest: vi.fn(),
  sendSteeringRequest: vi.fn(),
  stopAgentRunReliably: vi.fn(),
  fetchAgentRunStatus: vi.fn(),
  generateClientRunToken: vi.fn(),
}))

const RUN_TOKEN = '0f8fad5b-d9cb-469f-a165-70867728950e'

// Helper to simulate SSE events
function createMockStreamController() {
  let callbacks: Parameters<typeof agentApi.streamAgentRequest>[1] | null = null

  const mockAbortController = {
    abort: vi.fn(),
    signal: {} as AbortSignal,
  }

  vi.mocked(agentApi.streamAgentRequest).mockImplementation((_request, cbs) => {
    callbacks = cbs
    return mockAbortController as unknown as AbortController
  })

  return {
    mockAbortController,
    getCallbacks: () => callbacks,
  }
}

describe('useAgentStream', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    vi.useFakeTimers()
    vi.mocked(agentApi.sendSteeringRequest).mockResolvedValue({
      message_id: 'steer-1',
      queued: true,
    })
    vi.mocked(agentApi.generateClientRunToken).mockReturnValue(RUN_TOKEN)
    vi.mocked(agentApi.stopAgentRunReliably).mockResolvedValue('recorded')
    // Default: nothing is running on the server (what an older server's 404 maps to).
    vi.mocked(agentApi.fetchAgentRunStatus).mockResolvedValue({ state: 'idle', run: null })
  })

  afterEach(() => {
    vi.clearAllTimers()
    vi.useRealTimers()
  })

  describe('initial state', () => {
    it('initializes with correct default state', () => {
      const { result } = renderHook(() => useAgentStream('test-project-id'))

      expect(result.current.isStreaming).toBe(false)
      expect(result.current.isThinking).toBe(false)
      expect(result.current.state.content).toBe('')
      expect(result.current.error).toBe(null)
    })

    it('accepts projectId parameter', () => {
      const { result } = renderHook(() => useAgentStream('my-project-123'))
      expect(result.current.isStreaming).toBe(false)
    })
  })

  describe('startStream', () => {
    it('sets isStreaming=true when startStream called', () => {
      const { result } = renderHook(() => useAgentStream('test-project-id'))

      act(() => {
        result.current.startStream({ message: 'test message' })
      })

      expect(result.current.isStreaming).toBe(true)
      expect(result.current.isThinking).toBe(true)
    })

    it('clears previous state on new stream', () => {
      const { result } = renderHook(() => useAgentStream('test-project-id'))
      const controller = createMockStreamController()

      // First stream
      act(() => {
        result.current.startStream({ message: 'first' })
      })

      const callbacks = controller.getCallbacks()!
      act(() => {
        callbacks.onContent?.('first content')
        callbacks.onDone?.({})
      })

      expect(result.current.state.content).toBe('first content')

      // Second stream should clear
      act(() => {
        result.current.startStream({ message: 'second' })
      })

      expect(result.current.state.content).toBe('')
    })

    it('ends the round and releases the stream even when done handling throws', () => {
      const onComplete = vi.fn()
      const onSegmentEnd = vi.fn(() => { throw new TypeError('segment end failed') })
      const { result } = renderHook(() =>
        useAgentStream('test-project-id', { onComplete, onSegmentEnd })
      )
      const controller = createMockStreamController()

      act(() => {
        result.current.startStream({ message: 'test' })
      })
      const callbacks = controller.getCallbacks()!
      act(() => {
        callbacks.onContent?.('delivered text')
      })
      // agentApi reports the throw as a diagnostic, not as onError.
      let thrown: unknown
      act(() => {
        try { callbacks.onDone?.({}) } catch (error) { thrown = error }
      })
      expect(thrown).toEqual(new TypeError('segment end failed'))

      expect(result.current.isStreaming).toBe(false)
      expect(result.current.isThinking).toBe(false)
      expect(onComplete).toHaveBeenCalledTimes(1)
      expect(onComplete).toHaveBeenCalledWith(expect.any(Array), expect.objectContaining({ partial: true }))
    })

    it('calls onStart callback', () => {
      const onStart = vi.fn()
      const { result } = renderHook(() =>
        useAgentStream('test-project-id', { onStart })
      )

      act(() => {
        result.current.startStream({ message: 'test' })
      })

      expect(onStart).toHaveBeenCalledTimes(1)
    })

    it('passes request parameters to streamAgentRequest', () => {
      const { result } = renderHook(() => useAgentStream('project-123'))

      act(() => {
        result.current.startStream({
          message: 'Hello AI',
          session_id: 'session-123',
          selected_text: 'selected',
        })
      })

      expect(agentApi.streamAgentRequest).toHaveBeenCalledWith(
        expect.objectContaining({
          project_id: 'project-123',
          message: 'Hello AI',
          session_id: 'session-123',
          selected_text: 'selected',
        }),
        expect.any(Object),
        { clientRunToken: RUN_TOKEN },
      )
    })

    it('reuses active session_id when next request omits it', () => {
      const { result } = renderHook(() => useAgentStream('project-123'))
      const controller = createMockStreamController()

      // First turn: receive session_started from backend
      act(() => {
        result.current.startStream({ message: 'first turn' })
      })
      const callbacks = controller.getCallbacks()!
      act(() => {
        callbacks.onSessionStarted?.('session-active-1')
      })

      // Second turn: caller does not pass session_id, hook should reuse active one
      act(() => {
        result.current.startStream({ message: 'second turn' })
      })

      expect(agentApi.streamAgentRequest).toHaveBeenLastCalledWith(
        expect.objectContaining({
          project_id: 'project-123',
          message: 'second turn',
          session_id: 'session-active-1',
        }),
        expect.any(Object),
        { clientRunToken: RUN_TOKEN },
      )
    })

    it('clears previous session_id when projectId changes', () => {
      const controller = createMockStreamController()
      const { result, rerender } = renderHook(
        ({ projectId }: { projectId: string }) => useAgentStream(projectId),
        { initialProps: { projectId: 'project-a' } }
      )

      act(() => {
        result.current.startStream({ message: 'first turn' })
      })

      const callbacks = controller.getCallbacks()!
      act(() => {
        callbacks.onSessionStarted?.('session-a-1')
      })

      expect(result.current.sessionId).toBe('session-a-1')

      act(() => {
        rerender({ projectId: 'project-b' })
      })

      expect(result.current.sessionId).toBe(null)

      act(() => {
        result.current.startStream({ message: 'new project turn' })
      })

      expect(agentApi.streamAgentRequest).toHaveBeenLastCalledWith(
        expect.objectContaining({
          project_id: 'project-b',
          message: 'new project turn',
          session_id: undefined,
        }),
        expect.any(Object),
        { clientRunToken: RUN_TOKEN },
      )
    })

    it('ignores late onSessionStarted from previous project after switch', () => {
      const controller = createMockStreamController()
      const { result, rerender } = renderHook(
        ({ projectId }: { projectId: string }) => useAgentStream(projectId),
        { initialProps: { projectId: 'project-a' } }
      )

      act(() => {
        result.current.startStream({ message: 'first turn' })
      })

      const previousCallbacks = controller.getCallbacks()!

      act(() => {
        rerender({ projectId: 'project-b' })
      })

      expect(controller.mockAbortController.abort).toHaveBeenCalledTimes(1)

      // Stale callback from the old project stream should be ignored.
      act(() => {
        previousCallbacks.onSessionStarted?.('session-a-late')
      })
      expect(result.current.sessionId).toBe(null)

      act(() => {
        result.current.startStream({ message: 'new project turn' })
      })

      expect(agentApi.streamAgentRequest).toHaveBeenLastCalledWith(
        expect.objectContaining({
          project_id: 'project-b',
          message: 'new project turn',
          session_id: undefined,
        }),
        expect.any(Object),
        { clientRunToken: RUN_TOKEN },
      )
    })

    it('ignores late onSessionStarted from a canceled stream in same project', () => {
      const controller = createMockStreamController()
      const { result } = renderHook(() => useAgentStream('project-123'))

      act(() => {
        result.current.startStream({ message: 'first turn' })
      })
      const firstCallbacks = controller.getCallbacks()!

      act(() => {
        result.current.startStream({ message: 'second turn' })
      })
      const secondCallbacks = controller.getCallbacks()!

      // Late callback from previous stream should be ignored.
      act(() => {
        firstCallbacks.onSessionStarted?.('session-old')
      })
      expect(result.current.sessionId).toBe(null)

      act(() => {
        secondCallbacks.onSessionStarted?.('session-new')
      })
      expect(result.current.sessionId).toBe('session-new')

      act(() => {
        result.current.startStream({ message: 'third turn' })
      })

      expect(agentApi.streamAgentRequest).toHaveBeenLastCalledWith(
        expect.objectContaining({
          project_id: 'project-123',
          message: 'third turn',
          session_id: 'session-new',
        }),
        expect.any(Object),
        { clientRunToken: RUN_TOKEN },
      )
    })

    it('ignores stale content callbacks from previous stream after restart', () => {
      const controller = createMockStreamController()
      const { result } = renderHook(() => useAgentStream('project-123'))

      act(() => {
        result.current.startStream({ message: 'first turn' })
      })
      const firstCallbacks = controller.getCallbacks()!

      act(() => {
        result.current.startStream({ message: 'second turn' })
      })
      const secondCallbacks = controller.getCallbacks()!

      // Stale content from canceled stream should be ignored.
      act(() => {
        firstCallbacks.onContent?.('stale-content')
      })
      act(() => {
        vi.advanceTimersByTime(100)
      })
      expect(result.current.state.content).toBe('')

      // Current stream content should still work.
      act(() => {
        secondCallbacks.onContent?.('fresh-content')
      })
      act(() => {
        vi.advanceTimersByTime(100)
      })
      expect(result.current.state.content).toBe('fresh-content')
    })
  })

  describe('content streaming', () => {
    it('accumulates content segments correctly', async () => {
      const { result } = renderHook(() => useAgentStream('test-project-id'))
      const controller = createMockStreamController()

      act(() => {
        result.current.startStream({ message: 'test' })
      })

      const callbacks = controller.getCallbacks()!

      act(() => {
        callbacks.onContentStart?.()
      })

      act(() => {
        callbacks.onContent?.('Hello')
      })
      act(() => {
        vi.runOnlyPendingTimers()
      })
      expect(result.current.state.content).toBe('Hello')

      act(() => {
        callbacks.onContent?.(' World')
      })
      act(() => {
        vi.runOnlyPendingTimers()
      })
      expect(result.current.state.content).toBe('Hello World')
    })

    it('creates content segment on onContentStart', () => {
      const onSegmentStart = vi.fn()
      const { result } = renderHook(() =>
        useAgentStream('test-project-id', { onSegmentStart })
      )
      const controller = createMockStreamController()

      act(() => {
        result.current.startStream({ message: 'test' })
      })

      const callbacks = controller.getCallbacks()!

      act(() => {
        callbacks.onContentStart?.()
      })

      expect(onSegmentStart).toHaveBeenCalledWith(
        expect.objectContaining({ type: 'content', isStreaming: true })
      )
    })

    it('updates segment content on onContent', () => {
      const onSegmentUpdate = vi.fn()
      const { result } = renderHook(() =>
        useAgentStream('test-project-id', { onSegmentUpdate })
      )
      const controller = createMockStreamController()

      act(() => {
        result.current.startStream({ message: 'test' })
      })

      const callbacks = controller.getCallbacks()!

      act(() => {
        callbacks.onContentStart?.()
        callbacks.onContent?.('Hello')
      })
      act(() => {
        vi.runOnlyPendingTimers()
      })

      expect(onSegmentUpdate).toHaveBeenCalledWith(
        expect.any(String),
        'Hello'
      )
    })

    it('marks segment as complete on onContentEnd', () => {
      const onComplete = vi.fn()
      const { result } = renderHook(() =>
        useAgentStream('test-project-id', { onComplete })
      )
      const controller = createMockStreamController()

      act(() => {
        result.current.startStream({ message: 'test' })
      })

      const callbacks = controller.getCallbacks()!

      act(() => {
        callbacks.onContentStart?.()
        callbacks.onContent?.('Hello')
        callbacks.onContentEnd?.()
        callbacks.onDone?.({})
      })

      expect(onComplete).toHaveBeenCalledWith(
        [expect.objectContaining({ type: 'content', content: 'Hello', isStreaming: false })],
        {}
      )
    })
  })

  describe('tool calls', () => {
    it('handles tool calls with pending status', async () => {
      const onSegmentStart = vi.fn()
      const { result } = renderHook(() =>
        useAgentStream('test-project-id', { onSegmentStart })
      )
      const controller = createMockStreamController()

      act(() => {
        result.current.startStream({ message: 'test' })
      })

      const callbacks = controller.getCallbacks()!

      act(() => {
        callbacks.onToolCall?.('create_file', { title: 'test.txt' })
      })

      expect(onSegmentStart).toHaveBeenCalledWith(
        expect.objectContaining({
          type: 'tool_calls',
          toolCalls: [expect.objectContaining({ tool_name: 'create_file', status: 'pending' })],
        })
      )
    })

    it('creates tool_calls segment on first tool call', async () => {
      const onSegmentStart = vi.fn()
      const { result } = renderHook(() =>
        useAgentStream('test-project-id', { onSegmentStart })
      )
      const controller = createMockStreamController()

      act(() => {
        result.current.startStream({ message: 'test' })
      })

      const callbacks = controller.getCallbacks()!

      act(() => {
        callbacks.onToolCall?.('create_file', { title: 'test.txt' })
      })

      expect(onSegmentStart).toHaveBeenCalledWith(
        expect.objectContaining({
          type: 'tool_calls',
          isStreaming: true,
        })
      )
    })

    it('updates tool status on tool result', async () => {
      const onSegmentUpdateToolCalls = vi.fn()
      const { result } = renderHook(() =>
        useAgentStream('test-project-id', { onSegmentUpdateToolCalls })
      )
      const controller = createMockStreamController()

      act(() => {
        result.current.startStream({ message: 'test' })
      })

      const callbacks = controller.getCallbacks()!

      act(() => {
        callbacks.onToolCall?.('create_file', { title: 'test.txt' })
      })

      act(() => {
        callbacks.onToolResult?.('create_file', 'success', { file_id: '123' })
      })

      expect(onSegmentUpdateToolCalls).toHaveBeenCalledWith(
        expect.any(String),
        [expect.objectContaining({ status: 'success', result: { file_id: '123' } })]
      )
    })

    it('matches tool results by tool_use_id when tool names are duplicated', async () => {
      const onSegmentUpdateToolCalls = vi.fn()
      const { result } = renderHook(() =>
        useAgentStream('test-project-id', { onSegmentUpdateToolCalls })
      )
      const controller = createMockStreamController()

      act(() => {
        result.current.startStream({ message: 'test' })
      })

      const callbacks = controller.getCallbacks()!

      act(() => {
        callbacks.onToolCall?.('update_project', { tasks: ['a'] }, 'tool-1')
        callbacks.onToolCall?.('update_project', { tasks: ['b'] }, 'tool-2')
      })

      act(() => {
        callbacks.onToolResult?.('update_project', 'success', { idx: 2 }, undefined, 'tool-2')
      })

      expect(onSegmentUpdateToolCalls).toHaveBeenLastCalledWith(
        expect.any(String),
        [
          expect.objectContaining({ id: 'tool-1', status: 'pending' }),
          expect.objectContaining({ id: 'tool-2', status: 'success', result: { idx: 2 } }),
        ]
      )
    })

    it('replaces a resolved write_chapter card when the server re-sends it under the same tool_use_id', async () => {
      const onSegmentStart = vi.fn()
      const onSegmentUpdateToolCalls = vi.fn()
      const onToolResult = vi.fn()
      const { result } = renderHook(() =>
        useAgentStream('test-project-id', { onSegmentStart, onSegmentUpdateToolCalls, onToolResult })
      )
      const controller = createMockStreamController()

      act(() => {
        result.current.startStream({ message: 'test' })
      })

      const callbacks = controller.getCallbacks()!
      const armed = {
        id: 'ch-2', title: '第2章 旧城', file_type: 'draft', chapter: 2,
        action: 'replaced', awaiting_body: true, previous_length: 2400, previous_word_count: 2400,
      }
      const saved = {
        id: 'ch-2', title: '第2章 旧城', file_type: 'draft', chapter: 2, action: 'replaced',
        previous_length: 2400, previous_word_count: 2400, mutation_applied: true, body_saved: true,
        new_length: 1800, new_word_count: 1800, updated_at: '2026-11-16T08:00:00Z',
        undo: { before_version_number: 4, expected_after_updated_at: '2026-11-16T08:00:00Z' },
      }

      act(() => {
        callbacks.onToolCall?.('write_chapter', { chapter: 2 }, 'wc-1')
        callbacks.onToolResult?.('write_chapter', 'success', armed, undefined, 'wc-1')
      })
      const toolSegmentId = onSegmentStart.mock.calls
        .map(([segment]) => segment)
        .find(segment => segment.type === 'tool_calls')!.id

      // The chapter text streams as a reply, then the saved card arrives for the same call.
      act(() => {
        callbacks.onContentStart?.()
        callbacks.onContent?.('第二章换好了。')
        callbacks.onContentEnd?.()
        callbacks.onToolResult?.('write_chapter', 'success', saved, undefined, 'wc-1')
      })

      expect(onSegmentUpdateToolCalls).toHaveBeenLastCalledWith(toolSegmentId, [
        expect.objectContaining({ id: 'wc-1', status: 'success', result: saved }),
      ])
      expect(onToolResult).toHaveBeenCalledTimes(2)

      // A result for an unknown tool_use_id leaves the saved card alone.
      const callsBefore = onSegmentUpdateToolCalls.mock.calls.length
      act(() => {
        callbacks.onToolResult?.('write_chapter', 'success', { action: 'created' }, undefined, 'other-id')
      })
      expect(onSegmentUpdateToolCalls.mock.calls.slice(callsBefore)).not.toContainEqual([
        toolSegmentId,
        expect.anything(),
      ])
    })

    it('merges multiple tool calls into single segment', async () => {
      const onSegmentStart = vi.fn()
      const onSegmentUpdateToolCalls = vi.fn()
      const { result } = renderHook(() =>
        useAgentStream('test-project-id', { onSegmentStart, onSegmentUpdateToolCalls })
      )
      const controller = createMockStreamController()

      act(() => {
        result.current.startStream({ message: 'test' })
      })

      const callbacks = controller.getCallbacks()!

      act(() => {
        callbacks.onToolCall?.('create_file', { title: 'a.txt' })
        callbacks.onToolCall?.('edit_file', { file_id: '1' })
      })

      expect(onSegmentStart).toHaveBeenCalledTimes(1)
      expect(onSegmentUpdateToolCalls).toHaveBeenLastCalledWith(
        expect.any(String),
        expect.arrayContaining([
          expect.objectContaining({ tool_name: 'create_file' }),
          expect.objectContaining({ tool_name: 'edit_file' }),
        ])
      )
    })

    it('calls onToolCall and onToolResult callbacks', async () => {
      const onToolCall = vi.fn()
      const onToolResult = vi.fn()
      const { result } = renderHook(() =>
        useAgentStream('test-project-id', { onToolCall, onToolResult })
      )
      const controller = createMockStreamController()

      act(() => {
        result.current.startStream({ message: 'test' })
      })

      const callbacks = controller.getCallbacks()!

      act(() => {
        callbacks.onToolCall?.('create_file', { title: 'test.txt' })
      })

      expect(onToolCall).toHaveBeenCalledWith('create_file', { title: 'test.txt' })

      act(() => {
        callbacks.onToolResult?.('create_file', 'success', { id: '1' })
      })

      expect(onToolResult).toHaveBeenCalledWith('create_file', 'success', { id: '1' }, undefined)
    })

    it('marks tool_calls segment as complete when all tools done', async () => {
      const onSegmentEnd = vi.fn()
      const { result } = renderHook(() =>
        useAgentStream('test-project-id', { onSegmentEnd })
      )
      const controller = createMockStreamController()

      act(() => {
        result.current.startStream({ message: 'test' })
      })

      const callbacks = controller.getCallbacks()!

      act(() => {
        callbacks.onToolCall?.('tool1', {})
        callbacks.onToolCall?.('tool2', {})
      })

      expect(onSegmentEnd).not.toHaveBeenCalled()

      act(() => {
        callbacks.onToolResult?.('tool1', 'success')
      })

      // Still streaming because tool2 is pending
      expect(onSegmentEnd).not.toHaveBeenCalled()

      act(() => {
        callbacks.onToolResult?.('tool2', 'success')
      })

      // Now complete
      expect(onSegmentEnd).toHaveBeenCalledTimes(1)
    })
  })

  describe('reset', () => {
    it('resets state correctly', () => {
      const { result } = renderHook(() => useAgentStream('test-project-id'))
      const controller = createMockStreamController()

      act(() => {
        result.current.startStream({ message: 'test' })
      })

      const callbacks = controller.getCallbacks()!

      act(() => {
        callbacks.onContent?.('some content')
      })
      act(() => {
        vi.runOnlyPendingTimers()
      })

      expect(result.current.state.content).toBe('some content')
      expect(result.current.isStreaming).toBe(true)

      act(() => {
        result.current.reset()
      })

      expect(result.current.isStreaming).toBe(false)
      expect(result.current.state.content).toBe('')
      expect(result.current.error).toBe(null)
    })

    it('aborts ongoing stream on reset', () => {
      const { result } = renderHook(() => useAgentStream('test-project-id'))
      const controller = createMockStreamController()

      act(() => {
        result.current.startStream({ message: 'test' })
      })

      act(() => {
        result.current.reset()
      })

      expect(controller.mockAbortController.abort).toHaveBeenCalled()
    })

    it('clears active session so next stream does not reuse old session_id', () => {
      const { result } = renderHook(() => useAgentStream('project-123'))
      const controller = createMockStreamController()

      act(() => {
        result.current.startStream({ message: 'first turn' })
      })

      const callbacks = controller.getCallbacks()!
      act(() => {
        callbacks.onSessionStarted?.('session-old-1')
      })

      expect(result.current.sessionId).toBe('session-old-1')

      act(() => {
        result.current.reset()
      })

      expect(result.current.sessionId).toBe(null)

      act(() => {
        result.current.startStream({ message: 'new conversation' })
      })

      const [request] = vi.mocked(agentApi.streamAgentRequest).mock.calls.at(-1)!
      expect(request.session_id).toBeUndefined()
    })
  })

  describe('stop before run_started', () => {
    it('stops the run by its token, then drops the connection, when stop() is called before runId arrives', async () => {
      const { result } = renderHook(() => useAgentStream('test-project-id'))
      const controller = createMockStreamController()

      act(() => {
        result.current.startStream({ message: 'test' })
      })

      expect(result.current.isStreaming).toBe(true)

      await act(async () => {
        await result.current.stop({ keepFileIds: ['ch-typed'] })
      })

      // Dropping the connection no longer ends the run: the server applies the token stop
      // when the run registers.
      expect(agentApi.stopAgentRunReliably).toHaveBeenCalledTimes(1)
      expect(agentApi.stopAgentRunReliably).toHaveBeenCalledWith({
        agentRunId: null,
        clientRunToken: RUN_TOKEN,
        keepFileIds: ['ch-typed'],
      })
      expect(controller.mockAbortController.abort).toHaveBeenCalled()
      expect(result.current.isStreaming).toBe(false)
      expect(result.current.isThinking).toBe(false)
    })
  })

  describe('stop (author pressed stop)', () => {
    function startWithRun(runId: string | null = 'run-1') {
      const hook = renderHook(() => useAgentStream('test-project-id'))
      const controller = createMockStreamController()
      act(() => {
        hook.result.current.startStream({ message: 'test' })
      })
      if (runId) {
        act(() => {
          controller.getCallbacks()?.onRunStarted?.(runId)
        })
      }
      return { ...hook, controller }
    }

    it('asks the server to stop and keeps reading the stream until it wraps up', async () => {
      vi.mocked(agentApi.stopAgentRunReliably).mockResolvedValue('recorded')
      const { result, controller } = startWithRun()

      await act(async () => {
        result.current.stop()
      })

      expect(agentApi.stopAgentRunReliably).toHaveBeenCalledWith({
        agentRunId: 'run-1',
        clientRunToken: RUN_TOKEN,
        keepFileIds: [],
      })
      expect(controller.mockAbortController.abort).not.toHaveBeenCalled()
      expect(result.current.isStopping).toBe(true)

      act(() => {
        controller.getCallbacks()?.onWorkflowStopped?.({
          reason: 'user_stopped',
          agent_type: '',
          message: '已停止生成。',
        })
        controller.getCallbacks()?.onDone?.({})
      })
      act(() => {
        vi.advanceTimersByTime(STOP_GRACE_MS)
      })

      expect(result.current.isStreaming).toBe(false)
      expect(result.current.isStopping).toBe(false)
      expect(controller.mockAbortController.abort).not.toHaveBeenCalled()
    })

    it('passes the files the editor could not save to the stop request', async () => {
      vi.mocked(agentApi.stopAgentRunReliably).mockResolvedValue('recorded')
      const { result } = startWithRun()

      await act(async () => {
        await result.current.stop({ keepFileIds: ['ch-typed'] })
      })

      expect(agentApi.stopAgentRunReliably).toHaveBeenCalledWith(
        expect.objectContaining({ agentRunId: 'run-1', keepFileIds: ['ch-typed'] }),
      )
    })

    it('stays in 正在停止… until done arrives with this round\'s message id', async () => {
      vi.mocked(agentApi.stopAgentRunReliably).mockResolvedValue('recorded')
      const onComplete = vi.fn()
      const hook = renderHook(() => useAgentStream('test-project-id', { onComplete }))
      const controller = createMockStreamController()
      act(() => {
        hook.result.current.startStream({ message: 'test' })
      })
      act(() => {
        controller.getCallbacks()?.onRunStarted?.('run-1')
      })
      await act(async () => {
        hook.result.current.stop()
      })

      act(() => {
        controller.getCallbacks()?.onWorkflowStopped?.({
          reason: 'user_stopped',
          agent_type: '',
          message: '已停止生成。',
        })
      })
      // The stop card alone does not end the round: a send now would cut it off.
      expect(hook.result.current.isStreaming).toBe(true)
      expect(hook.result.current.isStopping).toBe(true)

      act(() => {
        controller.getCallbacks()?.onDone?.({
          assistant_message_id: 'assistant-7',
          session_id: 's-1',
          stop_reason: 'user_stopped',
          produced_output: false,
        })
      })
      expect(hook.result.current.isStreaming).toBe(false)
      expect(onComplete).toHaveBeenCalledWith(expect.any(Array), expect.objectContaining({
        assistantMessageId: 'assistant-7',
        stoppedByAuthor: true,
        producedOutput: false,
      }))
    })

    it('hands the stopped round\'s written files from done to onComplete', async () => {
      vi.mocked(agentApi.stopAgentRunReliably).mockResolvedValue('recorded')
      const onComplete = vi.fn()
      const hook = renderHook(() => useAgentStream('test-project-id', { onComplete }))
      const controller = createMockStreamController()
      act(() => {
        hook.result.current.startStream({ message: 'test' })
      })
      act(() => {
        controller.getCallbacks()?.onRunStarted?.('run-1')
      })
      await act(async () => {
        hook.result.current.stop()
      })
      act(() => {
        controller.getCallbacks()?.onDone?.({
          stop_reason: 'user_stopped',
          produced_output: true,
          written_files: [
            { id: 'ch-1', title: '雨夜', words: 1039 },
            { id: 'ch-2', title: '人物' },
            { id: 'ch-3', title: '' },
          ],
          unwritten_files: [{ id: 'ch-4', title: '周念' }],
        })
      })
      expect(onComplete).toHaveBeenCalledWith(expect.any(Array), expect.objectContaining({
        stoppedByAuthor: true,
        writtenFiles: [{ title: '雨夜', words: 1039 }, { title: '人物', words: null }],
        unwrittenFiles: [{ title: '周念', words: null }],
      }))
    })

    it.each([
      [
        { written_files: [{ id: 'ch-1', title: '雨夜', words: 1039 }, { id: 'ch-2', title: '人物', partial: true }] },
        { reason: 'completed', savedOutput: true,
          writtenFiles: [{ title: '雨夜', words: 1039 }, { title: '人物', words: null, partial: true }] },
      ],
      [{ no_file_changes: true }, { reason: 'completed', savedOutput: false, writtenFiles: [], noFileChanges: true }],
    ])('turns a completed round\'s write receipt %j into its end note', (receipt, outcome) => {
      const onComplete = vi.fn()
      const hook = renderHook(() => useAgentStream('test-project-id', { onComplete }))
      const controller = createMockStreamController()
      act(() => {
        hook.result.current.startStream({ message: 'test' })
      })
      act(() => {
        controller.getCallbacks()?.onDone?.({ assistant_message_id: 'assistant-8', ...receipt })
      })
      expect(onComplete).toHaveBeenCalledWith(expect.any(Array), expect.objectContaining({
        deliveryOutcome: { charged: true, removedFiles: [], ...outcome },
      }))
    })

    it.each([
      [{ delivery_incomplete: true, saved_output: true }, { reason: 'incomplete', savedOutput: true, writtenFiles: [] }],
      [{ delivery_incomplete: true, saved_output: false }, { reason: 'incomplete', savedOutput: false, writtenFiles: [] }],
      [
        { delivery_incomplete: true, saved_output: false, no_file_changes: true },
        { reason: 'incomplete', savedOutput: false, writtenFiles: [], noFileChanges: true },
      ],
      [
        { delivery_incomplete: true, saved_output: true, written_files: [{ id: 'ch-1', title: '雨夜' }] },
        { reason: 'incomplete', savedOutput: true, writtenFiles: [{ title: '雨夜', words: null }] },
      ],
      [
        { delivery_incomplete: true, saved_output: false,
          unwritten_files: [{ id: 'ch-2', title: '未完成章' }] },
        { reason: 'incomplete', savedOutput: false, writtenFiles: [],
          unwrittenFiles: [{ title: '未完成章', words: null }] },
      ],
    ])('uses the server completion receipt %j without inferring save state from named files', (receipt, outcome) => {
      const onComplete = vi.fn()
      const hook = renderHook(() => useAgentStream('test-project-id', { onComplete }))
      const controller = createMockStreamController()
      act(() => hook.result.current.startStream({ message: 'test' }))
      act(() => controller.getCallbacks()?.onDone?.({ assistant_message_id: 'assistant-incomplete', ...receipt }))

      expect(onComplete).toHaveBeenCalledWith(expect.any(Array), expect.objectContaining({
        deliveryOutcome: { charged: true, removedFiles: [], ...outcome },
      }))
    })

    it('leaves writtenFiles out when an older server sends a stopped done without them', async () => {
      vi.mocked(agentApi.stopAgentRunReliably).mockResolvedValue('recorded')
      const onComplete = vi.fn()
      const hook = renderHook(() => useAgentStream('test-project-id', { onComplete }))
      const controller = createMockStreamController()
      act(() => {
        hook.result.current.startStream({ message: 'test' })
      })
      act(() => {
        controller.getCallbacks()?.onRunStarted?.('run-1')
      })
      await act(async () => {
        hook.result.current.stop()
      })
      act(() => {
        controller.getCallbacks()?.onDone?.({ stop_reason: 'user_stopped', produced_output: true })
      })
      const meta = onComplete.mock.calls.at(-1)?.[1]
      expect(meta).toMatchObject({ stoppedByAuthor: true })
      expect(meta).not.toHaveProperty('writtenFiles')
    })

    it.each([
      // An older server ends a round whose connection drops: dropping it is the fallback
      // whenever the stop was not recorded.
      ['failed', false],
      ['not_running', false],
      // not_running: the server has no such run, so nothing will arrive on the stream.
      ['not_running', true],
    ] as const)(
      'drops the connection and ends the round locally when the stop comes back %s (server keeps rounds running: %s)',
      async (stopResult, detach) => {
        vi.mocked(agentApi.stopAgentRunReliably).mockResolvedValue(stopResult)
        const onComplete = vi.fn()
        const hook = renderHook(() => useAgentStream('test-project-id', { onComplete }))
        const controller = createMockStreamController()
        act(() => {
          hook.result.current.startStream({ message: 'test' })
        })
        act(() => {
          controller.getCallbacks()?.onRunStarted?.('run-1', detach)
        })

        await act(async () => {
          hook.result.current.stop()
        })

        expect(controller.mockAbortController.abort).toHaveBeenCalled()
        expect(hook.result.current.isStreaming).toBe(false)
        expect(onComplete).toHaveBeenCalledTimes(1)
        // The stop already went through the reliable helper: leaving must not send another.
        hook.unmount()
        expect(agentApi.stopAgentRunReliably).toHaveBeenCalledTimes(1)
      },
    )

    it('keeps the round open when the stop did not reach a server that keeps rounds running', async () => {
      // Dropping the connection would stop nothing there: the round would run on unseen.
      vi.mocked(agentApi.stopAgentRunReliably).mockResolvedValue('failed')
      const onComplete = vi.fn()
      const hook = renderHook(() => useAgentStream('test-project-id', { onComplete }))
      const controller = createMockStreamController()
      act(() => {
        hook.result.current.startStream({ message: 'test' })
      })
      act(() => {
        controller.getCallbacks()?.onRunStarted?.('run-1', true)
      })

      await act(async () => {
        hook.result.current.stop()
      })
      act(() => {
        vi.advanceTimersByTime(STOP_GRACE_MS * 3)
      })

      expect(controller.mockAbortController.abort).not.toHaveBeenCalled()
      expect(hook.result.current.isStreaming).toBe(true)
      expect(hook.result.current.isStopping).toBe(true)
      expect(onComplete).not.toHaveBeenCalled()

      // The re-sent stop lands: the server wraps the round up on the stream as usual.
      act(() => {
        controller.getCallbacks()?.onDone?.({ stop_reason: 'user_stopped', produced_output: false })
      })
      expect(hook.result.current.isStreaming).toBe(false)
      expect(onComplete).toHaveBeenCalledTimes(1)
    })

    it('waits for the stop to be recorded before timing the wrap-up on a server that keeps rounds running', async () => {
      let recordStop: (result: 'recorded') => void = () => {}
      vi.mocked(agentApi.stopAgentRunReliably).mockReturnValue(
        new Promise((resolve) => { recordStop = resolve }),
      )
      const hook = renderHook(() => useAgentStream('test-project-id'))
      const controller = createMockStreamController()
      act(() => {
        hook.result.current.startStream({ message: 'test' })
      })
      act(() => {
        controller.getCallbacks()?.onRunStarted?.('run-1', true)
      })
      act(() => {
        void hook.result.current.stop()
      })
      // The stop request is slow: the connection is not given up on meanwhile.
      act(() => {
        vi.advanceTimersByTime(STOP_GRACE_MS * 2)
      })
      expect(controller.mockAbortController.abort).not.toHaveBeenCalled()

      await act(async () => {
        recordStop('recorded')
      })
      act(() => {
        vi.advanceTimersByTime(STOP_GRACE_MS)
      })
      expect(controller.mockAbortController.abort).toHaveBeenCalled()
      expect(hook.result.current.isStreaming).toBe(false)
    })

    it('drops the connection when the server does not wrap up in time', async () => {
      vi.mocked(agentApi.stopAgentRunReliably).mockResolvedValue('recorded')
      const { result, controller } = startWithRun()

      await act(async () => {
        result.current.stop()
      })
      act(() => {
        vi.advanceTimersByTime(STOP_GRACE_MS)
      })

      expect(controller.mockAbortController.abort).toHaveBeenCalled()
      expect(result.current.isStreaming).toBe(false)
    })

    it('does nothing once the round already ended (done arrived while the editor was saving)', async () => {
      vi.mocked(agentApi.stopAgentRunReliably).mockResolvedValue('recorded')
      const { result, controller } = startWithRun()

      act(() => {
        controller.getCallbacks()?.onDone?.({ assistant_message_id: 'assistant-1' })
      })
      await act(async () => {
        result.current.stop()
      })
      act(() => {
        vi.advanceTimersByTime(STOP_GRACE_MS)
      })

      // No /stop for a finished run, and no fallback cancel that would drop the frames after done.
      expect(agentApi.stopAgentRunReliably).not.toHaveBeenCalled()
      expect(controller.mockAbortController.abort).not.toHaveBeenCalled()
      expect(result.current.isStopping).toBe(false)
    })

    it('ends the round locally on a second press while stopping', async () => {
      const { result, controller } = startWithRun()

      await act(async () => {
        result.current.stop()
      })
      expect(result.current.isStopping).toBe(true)
      await act(async () => {
        result.current.stop()
      })

      expect(controller.mockAbortController.abort).toHaveBeenCalled()
      expect(result.current.isStreaming).toBe(false)
      expect(agentApi.stopAgentRunReliably).toHaveBeenCalledTimes(1)
    })
  })

  describe('whenStreamClosed (start a new chat only after the stopped round wrapped up)', () => {
    function startStreaming() {
      const hook = renderHook(() => useAgentStream('test-project-id'))
      const controller = createMockStreamController()
      act(() => {
        hook.result.current.startStream({ message: 'test' })
      })
      act(() => {
        controller.getCallbacks()?.onRunStarted?.('run-1')
      })
      return { ...hook, controller }
    }

    it('resolves at once when no round is open', async () => {
      const { result } = renderHook(() => useAgentStream('test-project-id'))
      const settled = vi.fn()
      await act(async () => {
        void result.current.whenStreamClosed().then(settled)
      })
      expect(settled).toHaveBeenCalled()
    })

    it('waits past done for the frames that follow it, until the server closes the stream', async () => {
      vi.mocked(agentApi.stopAgentRunReliably).mockResolvedValue('recorded')
      const { result, controller } = startStreaming()
      const settled = vi.fn()
      await act(async () => {
        await result.current.stop()
        void result.current.whenStreamClosed().then(settled)
      })
      act(() => {
        controller.getCallbacks()?.onDone?.({ stop_reason: 'user_stopped', produced_output: false })
      })
      await act(async () => {})
      // done ended the round, but quota_refunded (removed blank files) may still follow.
      expect(result.current.isStreaming).toBe(false)
      expect(settled).not.toHaveBeenCalled()
      expect(controller.mockAbortController.abort).not.toHaveBeenCalled()

      await act(async () => {
        controller.getCallbacks()?.onClosed?.()
      })
      expect(settled).toHaveBeenCalled()
    })

    it('resolves when the connection is dropped instead (stop failed or timed out)', async () => {
      vi.mocked(agentApi.stopAgentRunReliably).mockResolvedValue('failed')
      const { result } = startStreaming()
      const settled = vi.fn()
      await act(async () => {
        void result.current.whenStreamClosed().then(settled)
        await result.current.stop()
      })
      expect(settled).toHaveBeenCalled()
    })

    it('does not wait forever for a server that never closes the stream', async () => {
      const { result } = startStreaming()
      const settled = vi.fn()
      await act(async () => {
        void result.current.whenStreamClosed().then(settled)
      })
      await act(async () => {
        vi.advanceTimersByTime(STOP_GRACE_MS)
      })
      expect(settled).toHaveBeenCalled()
    })
  })

  describe('prose segment boundaries', () => {
    it('delivers the text streamed before file_created first, so the prose count can restart there', () => {
      const onSegmentUpdate = vi.fn()
      const onBoundary = vi.fn()
      const { result } = renderHook(() =>
        useAgentStream('test-project-id', {
          onSegmentUpdate,
          onFileCreated: onBoundary,
        }),
      )
      const controller = createMockStreamController()
      act(() => {
        result.current.startStream({ message: 'test' })
      })
      act(() => {
        const callbacks = controller.getCallbacks()
        callbacks?.onContent?.('甲'.repeat(40))
        callbacks?.onFileCreated?.('file-1', 'draft', '第1章')
      })

      expect(onSegmentUpdate).toHaveBeenCalledWith(expect.any(String), '甲'.repeat(40))
      expect(onBoundary).toHaveBeenCalledTimes(1)
      expect(onSegmentUpdate.mock.invocationCallOrder[0]).toBeLessThan(onBoundary.mock.invocationCallOrder[0])
    })
  })

  describe('onComplete', () => {
    it('calls onComplete with segments on done', () => {
      const onComplete = vi.fn()
      const { result } = renderHook(() =>
        useAgentStream('test-project-id', { onComplete })
      )
      const controller = createMockStreamController()

      act(() => {
        result.current.startStream({ message: 'test' })
      })

      const callbacks = controller.getCallbacks()!

      act(() => {
        callbacks.onContentStart?.()
        callbacks.onContent?.('Hello')
        callbacks.onDone?.({})
      })

      expect(onComplete).toHaveBeenCalledWith(
        expect.arrayContaining([
          expect.objectContaining({ content: 'Hello' })
        ]),
        {}
      )
    })

    it('passes completion metadata when done includes persisted assistant identifiers', () => {
      const onComplete = vi.fn()
      const { result } = renderHook(() =>
        useAgentStream('test-project-id', { onComplete })
      )
      const controller = createMockStreamController()

      act(() => {
        result.current.startStream({ message: 'test' })
      })

      const callbacks = controller.getCallbacks()!

      act(() => {
        callbacks.onDone?.({
          assistant_message_id: 'assistant-1',
          session_id: 'session-1',
        })
      })

      expect(onComplete).toHaveBeenCalledWith(
        expect.any(Array),
        {
          assistantMessageId: 'assistant-1',
          sessionId: 'session-1',
        },
      )
    })

    it.each([true, false])('maps explicit file_mutated=%s into completion metadata', (fileMutated) => {
      const onComplete = vi.fn()
      const { result } = renderHook(() =>
        useAgentStream('test-project-id', { onComplete })
      )
      const controller = createMockStreamController()

      act(() => {
        result.current.startStream({ message: 'test' })
      })

      act(() => {
        controller.getCallbacks()!.onDone?.({ file_mutated: fileMutated })
      })

      expect(onComplete).toHaveBeenCalledWith(
        expect.any(Array),
        { confirmedFileMutation: fileMutated },
      )
    })

    it('does not carry a previous mutation confirmation into the next stream', () => {
      const onComplete = vi.fn()
      const { result } = renderHook(() =>
        useAgentStream('test-project-id', { onComplete })
      )
      const controller = createMockStreamController()

      act(() => result.current.startStream({ message: 'first' }))
      act(() => controller.getCallbacks()!.onDone?.({ file_mutated: true }))
      act(() => result.current.startStream({ message: 'second' }))
      act(() => controller.getCallbacks()!.onDone?.({}))

      expect(onComplete).toHaveBeenNthCalledWith(
        1,
        expect.any(Array),
        { confirmedFileMutation: true },
      )
      expect(onComplete).toHaveBeenNthCalledWith(2, expect.any(Array), {})
    })

    it('prevents duplicate onComplete calls', () => {
      const onComplete = vi.fn()
      const { result } = renderHook(() =>
        useAgentStream('test-project-id', { onComplete })
      )
      const controller = createMockStreamController()

      act(() => {
        result.current.startStream({ message: 'test' })
      })

      const callbacks = controller.getCallbacks()!

      act(() => {
        callbacks.onDone?.({ file_mutated: true })
        callbacks.onDone?.({ file_mutated: true }) // Second terminal event
      })

      expect(onComplete).toHaveBeenCalledTimes(1)
      expect(onComplete).toHaveBeenCalledWith(
        expect.any(Array),
        { confirmedFileMutation: true },
      )
    })
  })

  describe('error handling', () => {
    it('sets error state on error', async () => {
      const { result } = renderHook(() => useAgentStream('test-project-id'))
      const controller = createMockStreamController()

      act(() => {
        result.current.startStream({ message: 'test' })
      })

      const callbacks = controller.getCallbacks()!

      act(() => {
        callbacks.onError?.('Something went wrong')
      })

      expect(result.current.error).toBe('Something went wrong')
      expect(result.current.isStreaming).toBe(false)
    })

    it('retains retryable from the current error and resets it for the next stream', () => {
      const { result } = renderHook(() => useAgentStream('test-project-id'))
      const controller = createMockStreamController()

      act(() => result.current.startStream({ message: 'first' }))
      act(() => controller.getCallbacks()!.onError?.('temporary', 'TEMP', true))
      expect(result.current.retryable).toBe(true)
      act(() => vi.advanceTimersByTime(3000))
      expect(result.current.error).toBe('temporary')

      act(() => result.current.startStream({ message: 'second' }))
      expect(result.current.retryable).toBe(false)
    })

    it('keeps non-retryable stream errors visible instead of auto-dismissing them', () => {
      const { result } = renderHook(() => useAgentStream('test-project-id'))
      const controller = createMockStreamController()

      act(() => result.current.startStream({ message: 'first' }))
      act(() =>
        controller.getCallbacks()!.onError?.('上下文过长', 'ERR_AGENT_CONTEXT_TOO_LONG', false),
      )
      act(() => vi.advanceTimersByTime(10000))

      expect(result.current.error).toBe('上下文过长')
      expect(result.current.errorCode).toBe('ERR_AGENT_CONTEXT_TOO_LONG')

      act(() => result.current.startStream({ message: 'second' }))
      expect(result.current.error).toBeNull()
    })

    it('calls onError callback', () => {
      const onError = vi.fn()
      const { result } = renderHook(() =>
        useAgentStream('test-project-id', { onError })
      )
      const controller = createMockStreamController()

      act(() => {
        result.current.startStream({ message: 'test' })
      })

      const callbacks = controller.getCallbacks()!

      act(() => {
        callbacks.onError?.('Test error')
      })

      expect(onError).toHaveBeenCalledWith('Test error')
    })

    it('sets isStreaming to false on error', () => {
      const { result } = renderHook(() => useAgentStream('test-project-id'))
      const controller = createMockStreamController()

      act(() => {
        result.current.startStream({ message: 'test' })
      })

      expect(result.current.isStreaming).toBe(true)

      const callbacks = controller.getCallbacks()!

      act(() => {
        callbacks.onError?.('Test error')
      })

      expect(result.current.isStreaming).toBe(false)
      expect(result.current.isThinking).toBe(false)
    })

    it('clearError clears error, errorCode, state.error, state.errorCode, and retryable', async () => {
      const { result } = renderHook(() => useAgentStream('test-project-id'))
      const controller = createMockStreamController()

      act(() => result.current.startStream({ message: 'first' }))
      act(() => controller.getCallbacks()!.onRunStarted?.('run-1', false))
      // A transport drop surfaces once the run status says nothing is running any more.
      await act(async () => {
        controller.getCallbacks()!.onError?.('网络错误', 'STREAM_CLOSED', true)
      })

      expect(result.current.error).toBe('网络错误')
      expect(result.current.errorCode).toBe('STREAM_CLOSED')
      expect(result.current.state.error).toBe('网络错误')
      expect(result.current.state.errorCode).toBe('STREAM_CLOSED')
      expect(result.current.retryable).toBe(true)

      act(() => result.current.clearError())

      expect(result.current.error).toBeNull()
      expect(result.current.errorCode).toBeNull()
      expect(result.current.state.error).toBeNull()
      expect(result.current.state.errorCode).toBeNull()
      expect(result.current.retryable).toBe(false)
    })
  })

  describe('context items', () => {
    it('handles context events', async () => {
      const onContext = vi.fn()
      const { result } = renderHook(() =>
        useAgentStream('test-project-id', { onContext })
      )
      const controller = createMockStreamController()

      act(() => {
        result.current.startStream({ message: 'test' })
      })

      const callbacks = controller.getCallbacks()!

      const contextItems = [
        { id: '1', type: 'draft', title: 'Chapter 1', content: '...' },
      ]

      act(() => {
        callbacks.onContext?.(contextItems, 500)
      })

      expect(onContext).toHaveBeenCalledWith(contextItems, 500)
    })
  })

  describe('thinking state', () => {
    it('handles thinking events', async () => {
      const onThinking = vi.fn()
      const { result } = renderHook(() =>
        useAgentStream('test-project-id', { onThinking })
      )
      const controller = createMockStreamController()

      act(() => {
        result.current.startStream({ message: 'test' })
      })

      const callbacks = controller.getCallbacks()!

      act(() => {
        callbacks.onThinking?.('Analyzing context...')
        callbacks.onThinking?.('Compacting conversation…', 'history_compaction')
      })

      expect(result.current.isThinking).toBe(true)
      expect(onThinking).toHaveBeenCalledWith('Analyzing context...', undefined)
      // The step code reaches the chat (it decides the compaction row), not just the text.
      expect(onThinking).toHaveBeenCalledWith('Compacting conversation…', 'history_compaction')
    })

    it('sets isThinking to false when content starts', async () => {
      const { result } = renderHook(() => useAgentStream('test-project-id'))
      const controller = createMockStreamController()

      act(() => {
        result.current.startStream({ message: 'test' })
      })

      expect(result.current.isThinking).toBe(true)

      const callbacks = controller.getCallbacks()!

      act(() => {
        callbacks.onContentStart?.()
      })

      expect(result.current.isThinking).toBe(false)
    })
  })

  describe('file operations', () => {
    it('calls onFileCreated callback', async () => {
      const onFileCreated = vi.fn()
      const { result } = renderHook(() =>
        useAgentStream('test-project-id', { onFileCreated })
      )
      const controller = createMockStreamController()

      act(() => {
        result.current.startStream({ message: 'test' })
      })

      const callbacks = controller.getCallbacks()!

      act(() => {
        callbacks.onFileCreated?.('file-123', 'draft', 'New File')
      })

      expect(onFileCreated).toHaveBeenCalledWith('file-123', 'draft', 'New File')
    })

    it('calls onFileContent callback', async () => {
      const onFileContent = vi.fn()
      const { result } = renderHook(() =>
        useAgentStream('test-project-id', { onFileContent })
      )
      const controller = createMockStreamController()

      act(() => {
        result.current.startStream({ message: 'test' })
      })

      const callbacks = controller.getCallbacks()!

      act(() => {
        callbacks.onFileContent?.('file-123', 'content chunk')
      })

      expect(onFileContent).toHaveBeenCalledWith('file-123', 'content chunk')
    })

    it('calls onFileEditStart, onFileEditApplied, onFileEditEnd callbacks', async () => {
      const onFileEditStart = vi.fn()
      const onFileEditApplied = vi.fn()
      const onFileEditEnd = vi.fn()

      const { result } = renderHook(() =>
        useAgentStream('test-project-id', {
          onFileEditStart,
          onFileEditApplied,
          onFileEditEnd,
        })
      )
      const controller = createMockStreamController()

      act(() => {
        result.current.startStream({ message: 'test' })
      })

      const callbacks = controller.getCallbacks()!

      act(() => {
        callbacks.onFileEditStart?.('file-123', 'Edit File', 3)
      })
      expect(onFileEditStart).toHaveBeenCalledWith('file-123', 'Edit File', 3, undefined)

      act(() => {
        callbacks.onFileEditApplied?.(0, 'replace')
      })
      expect(onFileEditApplied).toHaveBeenCalledWith(0, 'replace')

      act(() => {
        callbacks.onFileEditEnd?.('file-123', 3)
      })
      expect(onFileEditEnd).toHaveBeenCalledWith(
        'file-123',
        3,
        undefined,
        undefined,
        undefined,
        undefined,
        undefined,
      )
    })
  })

  describe('workflow events', () => {
    it('handles workflow_stopped event', async () => {
      const onWorkflowStopped = vi.fn()
      const { result } = renderHook(() =>
        useAgentStream('test-project-id', { onWorkflowStopped })
      )
      const controller = createMockStreamController()

      act(() => {
        result.current.startStream({ message: 'test' })
      })

      const callbacks = controller.getCallbacks()!

      act(() => {
        callbacks.onWorkflowStopped?.({
          reason: 'clarification_needed',
          agent_type: 'writer',
          message: 'Need more info',
        })
      })

      expect(result.current.isStreaming).toBe(false)
      expect(onWorkflowStopped).toHaveBeenCalledWith({
        reason: 'clarification_needed',
        agent_type: 'writer',
        message: 'Need more info',
      })
    })

    it('handles iteration_exhausted event', async () => {
      const onIterationExhausted = vi.fn()
      const { result } = renderHook(() =>
        useAgentStream('test-project-id', { onIterationExhausted })
      )
      const controller = createMockStreamController()

      act(() => {
        result.current.startStream({ message: 'test' })
      })

      const callbacks = controller.getCallbacks()!

      act(() => {
        callbacks.onIterationExhausted?.('tool_call', 10, 10, 'Max iterations reached', 'writer', 'wall_clock')
      })

      expect(onIterationExhausted).toHaveBeenCalledWith('tool_call', 10, 10, 'Max iterations reached', 'writer', 'wall_clock')
    })

    it('forwards done.charged on user_stopped completionMeta', () => {
      const onComplete = vi.fn()
      const { result } = renderHook(() =>
        useAgentStream('test-project-id', { onComplete })
      )
      const controller = createMockStreamController()

      act(() => {
        result.current.startStream({ message: 'test' })
      })
      let callbacks = controller.getCallbacks()!
      act(() => {
        callbacks.onDone?.({
          stop_reason: 'user_stopped',
          charged: true,
          produced_output: false,
          assistant_message_id: 'msg-charged',
        })
      })
      expect(onComplete).toHaveBeenLastCalledWith(
        [],
        expect.objectContaining({
          stoppedByAuthor: true,
          charged: true,
          producedOutput: false,
          assistantMessageId: 'msg-charged',
        }),
      )

      act(() => {
        result.current.startStream({ message: 'test 2' })
      })
      callbacks = controller.getCallbacks()!
      act(() => {
        callbacks.onDone?.({
          stop_reason: 'user_stopped',
          charged: false,
          produced_output: false,
          assistant_message_id: 'msg-refunded',
        })
      })
      expect(onComplete).toHaveBeenLastCalledWith(
        [],
        expect.objectContaining({
          stoppedByAuthor: true,
          charged: false,
          producedOutput: false,
          assistantMessageId: 'msg-refunded',
        }),
      )
    })
  })

  describe('skill events', () => {
    it('handles skill_matched event', async () => {
      const onSkillMatched = vi.fn()
      const { result } = renderHook(() =>
        useAgentStream('test-project-id', { onSkillMatched })
      )
      const controller = createMockStreamController()

      act(() => {
        result.current.startStream({ message: 'test' })
      })

      const callbacks = controller.getCallbacks()!

      act(() => {
        callbacks.onSkillMatched?.('skill-123', 'Auto-correct', '/fix')
      })

      expect(onSkillMatched).toHaveBeenCalledWith('skill-123', 'Auto-correct', '/fix')
    })
  })

  describe('steering', () => {
    it('throws when no active session exists', async () => {
      const { result } = renderHook(() => useAgentStream('test-project-id'))

      await expect(result.current.sendSteeringMessage('hi')).rejects.toThrow(
        'No active session for steering'
      )
    })

    it('routes steering through sendSteeringRequest with current session id', async () => {
      const { result } = renderHook(() => useAgentStream('test-project-id'))
      const controller = createMockStreamController()

      act(() => {
        result.current.startStream({ message: 'test' })
      })

      const callbacks = controller.getCallbacks()!
      act(() => {
        callbacks.onSessionStarted?.('session-123')
      })

      await act(async () => {
        await result.current.sendSteeringMessage('Please focus on chapter 2')
      })

      expect(agentApi.sendSteeringRequest).toHaveBeenCalledWith(
        'session-123',
        'Please focus on chapter 2'
      )
    })
  })

  describe('callback freshness', () => {
    it('uses latest callbacks for stream events after rerender', () => {
      const onSessionStartedV1 = vi.fn()
      const onSteeringReceivedV1 = vi.fn()

      const onSessionStartedV2 = vi.fn()
      const onSteeringReceivedV2 = vi.fn()

      type CallbackProps = {
        onSessionStarted: (sessionId: string) => void
        onSteeringReceived: (messageId: string, preview: string) => void
      }

      const { result, rerender } = renderHook(
        (props: CallbackProps) =>
          useAgentStream('test-project-id', {
            onSessionStarted: props.onSessionStarted,
            onSteeringReceived: props.onSteeringReceived,
          }),
        {
          initialProps: {
            onSessionStarted: onSessionStartedV1,
            onSteeringReceived: onSteeringReceivedV1,
          },
        }
      )
      const controller = createMockStreamController()

      act(() => {
        result.current.startStream({ message: 'first' })
      })
      let callbacks = controller.getCallbacks()!
      act(() => {
        callbacks.onSessionStarted?.('session-v1')
        callbacks.onSteeringReceived?.('steer-v1', 'preview-v1')
      })

      expect(onSessionStartedV1).toHaveBeenCalledWith('session-v1')
      expect(onSteeringReceivedV1).toHaveBeenCalledWith('steer-v1', 'preview-v1')

      rerender({
        onSessionStarted: onSessionStartedV2,
        onSteeringReceived: onSteeringReceivedV2,
      })

      act(() => {
        result.current.startStream({ message: 'second' })
      })
      callbacks = controller.getCallbacks()!
      act(() => {
        callbacks.onSessionStarted?.('session-v2')
        callbacks.onSteeringReceived?.('steer-v2', 'preview-v2')
      })

      expect(onSessionStartedV2).toHaveBeenCalledWith('session-v2')
      expect(onSteeringReceivedV2).toHaveBeenCalledWith('steer-v2', 'preview-v2')

      expect(onSessionStartedV1).toHaveBeenCalledTimes(1)
      expect(onSteeringReceivedV1).toHaveBeenCalledTimes(1)
    })

    it('forwards ui_action on the current request without carrying it to the next round', () => {
      const { result } = renderHook(() => useAgentStream('test-project-id'))
      const controller = createMockStreamController()

      act(() => {
        result.current.startStream({
          message: '请对《第一章》做一次去AI味润色。',
          ui_action: 'natural_polish',
          metadata: { current_file_id: 'ch-1' },
        })
      })

      expect(agentApi.streamAgentRequest).toHaveBeenNthCalledWith(
        1,
        expect.objectContaining({
          project_id: 'test-project-id',
          ui_action: 'natural_polish',
          metadata: { current_file_id: 'ch-1' },
        }),
        expect.any(Object),
        { clientRunToken: RUN_TOKEN },
      )

      act(() => {
        controller.getCallbacks()?.onDone?.({ assistant_message_id: 'assistant-1' })
      })

      act(() => {
        result.current.startStream({
          message: '继续下一段',
          metadata: { current_file_id: 'ch-1' },
        })
      })

      const secondRequest = vi.mocked(agentApi.streamAgentRequest).mock.calls[1]?.[0]
      expect(secondRequest?.ui_action).toBeUndefined()
    })
  })

  describe('background mode (the connection dropped, the server run may still be alive)', () => {
    const runningStatus = (run: Partial<agentApi.AgentRunStatusRun> = {}): agentApi.AgentRunStatus => ({
      state: 'running',
      run: {
        agent_run_id: 'run-1',
        project_id: 'test-project-id',
        session_id: 'sess-1',
        client_run_token: RUN_TOKEN,
        detached: true,
        stop_requested: false,
        elapsed_ms: 1000,
        ...run,
      },
    })
    const idleStatus: agentApi.AgentRunStatus = { state: 'idle', run: null }
    const busyStatus: agentApi.AgentRunStatus = { state: 'busy', run: null }

    const advance = (ms: number) => act(async () => { await vi.advanceTimersByTimeAsync(ms) })

    function startRound({ runId = 'run-1' as string | null, projectId = 'test-project-id' } = {}) {
      const events: string[] = []
      const onError = vi.fn(() => { events.push('error') })
      const onComplete = vi.fn(() => { events.push('complete') })
      const onBackgroundRunConcluded = vi.fn(() => { events.push('concluded') })
      const hook = renderHook(
        (props: { projectId: string }) =>
          useAgentStream(props.projectId, { onError, onComplete, onBackgroundRunConcluded, contentFlushIntervalMs: 0 }),
        { initialProps: { projectId } },
      )
      const controller = createMockStreamController()
      act(() => {
        hook.result.current.startStream({ message: 'write chapter 3' })
      })
      if (runId) {
        act(() => {
          controller.getCallbacks()?.onRunStarted?.(runId, true)
        })
      }
      const drop = () => act(async () => {
        controller.getCallbacks()?.onError?.('Connection lost', 'STREAM_ERROR', true)
      })
      return { ...hook, controller, drop, events, onError, onComplete, onBackgroundRunConcluded }
    }

    it('keeps the round open while the server run is alive, then ends it once when the server reports it over', async () => {
      vi.mocked(agentApi.fetchAgentRunStatus).mockResolvedValue(runningStatus())
      const { result, controller, drop, events, onError, onComplete, onBackgroundRunConcluded } = startRound()
      act(() => {
        controller.getCallbacks()?.onContentStart?.()
        controller.getCallbacks()?.onContent?.('Text received before the drop.')
      })

      await drop()

      // No error, no retry prompt: the round is still running without this connection.
      expect(result.current.isStreaming).toBe(true)
      expect(result.current.backgroundRun).toBe('running')
      expect(result.current.error).toBeNull()
      expect(result.current.state.content).toBe('Text received before the drop.')
      expect(onError).not.toHaveBeenCalled()
      expect(onComplete).not.toHaveBeenCalled()
      expect(agentApi.fetchAgentRunStatus).toHaveBeenCalledWith({ agentRunId: 'run-1', clientRunToken: RUN_TOKEN })
      // Followed by read-only status checks only: the generation request is never re-sent.
      await advance(3000)
      await advance(3000)
      expect(agentApi.fetchAgentRunStatus).toHaveBeenCalledTimes(3)
      expect(agentApi.streamAgentRequest).toHaveBeenCalledTimes(1)
      expect(result.current.isStreaming).toBe(true)

      vi.mocked(agentApi.fetchAgentRunStatus).mockResolvedValue(idleStatus)
      await advance(3000)

      expect(result.current.isStreaming).toBe(false)
      expect(result.current.backgroundRun).toBeNull()
      expect(result.current.error).toBe('Connection lost')
      expect(result.current.errorCode).toBe('STREAM_ERROR')
      expect(result.current.retryable).toBe(true)
      expect(onError).toHaveBeenCalledTimes(1)
      expect(onError).toHaveBeenCalledWith('Connection lost', 'STREAM_ERROR', true)
      expect(onComplete).toHaveBeenCalledTimes(1)
      expect(onComplete).toHaveBeenCalledWith(expect.any(Array), expect.objectContaining({ partial: true }))
      // The caller hears that this error ends a background run before the error itself.
      expect(events).toEqual(['concluded', 'error', 'complete'])
      expect(onBackgroundRunConcluded).toHaveBeenCalledWith(
        expect.objectContaining({ outcome: 'idle', wasRunning: true, stopRequested: false, attached: false }),
      )

      // Over: no further status checks.
      await advance(30000)
      expect(agentApi.fetchAgentRunStatus).toHaveBeenCalledTimes(4)
    })

    it('ends the round right after the first status check when nothing is running (an older server)', async () => {
      const { result, drop, onError, onComplete, onBackgroundRunConcluded } = startRound()

      await drop()

      expect(agentApi.fetchAgentRunStatus).toHaveBeenCalledTimes(1)
      expect(result.current.isStreaming).toBe(false)
      expect(result.current.backgroundRun).toBeNull()
      expect(result.current.errorCode).toBe('STREAM_ERROR')
      expect(onError).toHaveBeenCalledWith('Connection lost', 'STREAM_ERROR', true)
      expect(onComplete).toHaveBeenCalledTimes(1)
      expect(onBackgroundRunConcluded).toHaveBeenCalledWith(expect.objectContaining({ outcome: 'idle', wasRunning: false }))
    })

    it('shows "checking" until the server answers, and keeps waiting while the account slot is still busy', async () => {
      // Unknown (network error, 5xx): neither running nor over.
      vi.mocked(agentApi.fetchAgentRunStatus).mockResolvedValue(null)
      const { result, drop, onError } = startRound()

      await drop()
      expect(result.current.backgroundRun).toBe('checking')
      expect(result.current.isStreaming).toBe(true)
      await advance(3000)
      expect(result.current.backgroundRun).toBe('checking')

      vi.mocked(agentApi.fetchAgentRunStatus).mockResolvedValue(busyStatus)
      await advance(3000)
      expect(result.current.backgroundRun).toBe('running')

      // A failed check later does not take the confirmed state back.
      vi.mocked(agentApi.fetchAgentRunStatus).mockResolvedValue(null)
      await advance(3000)
      expect(result.current.backgroundRun).toBe('running')
      expect(result.current.isStreaming).toBe(true)
      expect(onError).not.toHaveBeenCalled()
    })

    it.each([
      ['the server says nothing is running', idleStatus],
      ['the server cannot be reached', null],
    ])('gives a request that never got response headers a short while to show up, then ends it as a failed send when %s', async (_label, status) => {
      vi.mocked(agentApi.fetchAgentRunStatus).mockResolvedValue(status)
      const { result, drop, onError, onBackgroundRunConcluded } = startRound({ runId: null })

      await drop()
      // The request may still be on its way to the server: one answer proves nothing.
      expect(agentApi.fetchAgentRunStatus).toHaveBeenCalledWith({ agentRunId: null, clientRunToken: RUN_TOKEN })
      expect(result.current.isStreaming).toBe(true)
      expect(result.current.backgroundRun).toBe('checking')
      await advance(BACKGROUND_IDLE_CONFIRM_WINDOW_MS - 100)
      expect(result.current.isStreaming).toBe(true)
      expect(onError).not.toHaveBeenCalled()

      await advance(100)
      expect(result.current.isStreaming).toBe(false)
      expect(onError).toHaveBeenCalledTimes(1)
      expect(onBackgroundRunConcluded).toHaveBeenCalledWith(
        expect.objectContaining({ outcome: 'idle', wasRunning: false }),
      )
      expect(agentApi.fetchAgentRunStatus).toHaveBeenCalledTimes(2)
      // Retrying stays the author's decision.
      expect(agentApi.streamAgentRequest).toHaveBeenCalledTimes(1)
    })

    it('keeps asking about a run known to exist while the server cannot be reached', async () => {
      vi.mocked(agentApi.fetchAgentRunStatus).mockResolvedValue(null)
      const { result, drop, onError } = startRound()

      await drop()
      await advance(60_000)

      expect(result.current.isStreaming).toBe(true)
      expect(onError).not.toHaveBeenCalled()
    })

    it.each([
      ['with a run id', 'run-1'],
      ['without a run id', null],
    ])('ends the round at once, without asking, when the server answered %s and did not say it keeps rounds running', async (_label, runId) => {
      // That server ends a round when its connection drops: the old behaviour stays.
      const onError = vi.fn()
      const hook = renderHook(() => useAgentStream('test-project-id', { onError }))
      const controller = createMockStreamController()
      act(() => {
        hook.result.current.startStream({ message: 'test' })
      })
      act(() => {
        controller.getCallbacks()?.onResponseStarted?.(false)
        if (runId) controller.getCallbacks()?.onRunStarted?.(runId, false)
      })

      await act(async () => {
        controller.getCallbacks()?.onError?.('Connection lost', 'STREAM_ERROR', true)
      })

      expect(agentApi.fetchAgentRunStatus).not.toHaveBeenCalled()
      expect(hook.result.current.backgroundRun).toBeNull()
      expect(hook.result.current.isStreaming).toBe(false)
      expect(onError).toHaveBeenCalledWith('Connection lost', 'STREAM_ERROR', true)
    })

    it('follows a run that registered after all, even though no response headers arrived', async () => {
      const { result, drop, onError } = startRound({ runId: null })
      await drop()

      vi.mocked(agentApi.fetchAgentRunStatus).mockResolvedValue(runningStatus({ agent_run_id: 'run-late' }))
      await advance(BACKGROUND_IDLE_CONFIRM_INTERVAL_MS)
      expect(result.current.backgroundRun).toBe('running')
      await advance(3000)
      // The id the status revealed is used from then on, and one idle answer now settles it.
      expect(agentApi.fetchAgentRunStatus).toHaveBeenLastCalledWith({ agentRunId: 'run-late', clientRunToken: RUN_TOKEN })
      vi.mocked(agentApi.fetchAgentRunStatus).mockResolvedValue(idleStatus)
      await advance(3000)
      expect(result.current.isStreaming).toBe(false)
      expect(onError).toHaveBeenCalledTimes(1)
    })

    it('does not check the run status for a server error frame or a refusal', async () => {
      const { result, controller, onError, onBackgroundRunConcluded } = startRound()

      await act(async () => {
        controller.getCallbacks()?.onError?.('Upstream timed out', 'ERR_AGENT_UPSTREAM_TIMEOUT', true)
      })

      expect(agentApi.fetchAgentRunStatus).not.toHaveBeenCalled()
      expect(result.current.isStreaming).toBe(false)
      expect(onError).toHaveBeenCalledWith('Upstream timed out', 'ERR_AGENT_UPSTREAM_TIMEOUT', true)
      expect(onBackgroundRunConcluded).not.toHaveBeenCalled()
    })

    it('keeps following a stopping round when the connection drops before the stop arrived', async () => {
      // The server keeps rounds running, and the stop has not reached it: the round is
      // still alive, so no error and no Retry until the server reports it over.
      vi.mocked(agentApi.stopAgentRunReliably).mockResolvedValue('failed')
      vi.mocked(agentApi.fetchAgentRunStatus).mockResolvedValue(runningStatus())
      const { result, drop, onError } = startRound()
      await act(async () => {
        result.current.stop()
      })

      await drop()

      expect(result.current.backgroundRun).toBe('running')
      expect(result.current.isStreaming).toBe(true)
      expect(result.current.isStopping).toBe(true)
      expect(onError).not.toHaveBeenCalled()

      vi.mocked(agentApi.fetchAgentRunStatus).mockResolvedValue(idleStatus)
      await advance(3000)
      expect(result.current.isStreaming).toBe(false)
      expect(onError).toHaveBeenCalledTimes(1)
    })

    it.each(['recorded', 'failed'] as const)(
      'keeps following a stopping round whose connection dropped until the server reports it over (stop %s)',
      async (stopResult) => {
        // The wrap-up timer of the stop belongs to the dropped connection: ending the
        // round locally would skip looking for what the round left behind.
        vi.mocked(agentApi.stopAgentRunReliably).mockResolvedValue(stopResult)
        vi.mocked(agentApi.fetchAgentRunStatus).mockResolvedValue(runningStatus())
        const { result, drop, onError, onBackgroundRunConcluded } = startRound()
        await act(async () => {
          result.current.stop()
        })
        await drop()

        await advance(STOP_GRACE_MS * 2)

        expect(result.current.isStreaming).toBe(true)
        expect(result.current.backgroundRun).toBe('running')
        expect(onBackgroundRunConcluded).not.toHaveBeenCalled()

        vi.mocked(agentApi.fetchAgentRunStatus).mockResolvedValue(idleStatus)
        await advance(5000)
        expect(result.current.isStreaming).toBe(false)
        expect(onBackgroundRunConcluded).toHaveBeenCalledWith(
          expect.objectContaining({ outcome: 'idle', stopRequested: true }),
        )
        expect(onError).toHaveBeenCalledTimes(1)
      },
    )

    it('asks for the status instead of ending locally when the stop is answered after the connection dropped', async () => {
      let answerStop: (result: 'recorded') => void = () => {}
      vi.mocked(agentApi.stopAgentRunReliably).mockReturnValue(
        new Promise((resolve) => { answerStop = resolve }),
      )
      vi.mocked(agentApi.fetchAgentRunStatus).mockResolvedValue(runningStatus())
      const { result, drop, onBackgroundRunConcluded } = startRound()
      act(() => {
        void result.current.stop()
      })
      await drop()
      const checksBefore = vi.mocked(agentApi.fetchAgentRunStatus).mock.calls.length

      await act(async () => {
        answerStop('recorded')
      })
      await advance(STOP_GRACE_MS * 2)

      expect(vi.mocked(agentApi.fetchAgentRunStatus).mock.calls.length).toBeGreaterThan(checksBefore)
      expect(result.current.backgroundRun).toBe('running')
      expect(onBackgroundRunConcluded).not.toHaveBeenCalled()
    })

    it('ends the round at once when the connection drops after a stop on a server that cancels on disconnect', async () => {
      vi.mocked(agentApi.stopAgentRunReliably).mockResolvedValue('recorded')
      vi.mocked(agentApi.fetchAgentRunStatus).mockResolvedValue(runningStatus())
      const onError = vi.fn()
      const hook = renderHook(() => useAgentStream('test-project-id', { onError }))
      const controller = createMockStreamController()
      act(() => {
        hook.result.current.startStream({ message: 'test' })
      })
      act(() => {
        controller.getCallbacks()?.onRunStarted?.('run-1', false)
      })
      await act(async () => {
        hook.result.current.stop()
      })

      await act(async () => {
        controller.getCallbacks()?.onError?.('Connection lost', 'STREAM_ERROR', true)
      })

      expect(agentApi.fetchAgentRunStatus).not.toHaveBeenCalled()
      expect(hook.result.current.backgroundRun).toBeNull()
      expect(hook.result.current.isStreaming).toBe(false)
      expect(onError).toHaveBeenCalledTimes(1)
    })

    it('asks again at once when the page becomes visible or the network returns', async () => {
      vi.mocked(agentApi.fetchAgentRunStatus).mockResolvedValue(runningStatus())
      const { drop } = startRound()
      await drop()
      expect(agentApi.fetchAgentRunStatus).toHaveBeenCalledTimes(1)

      await act(async () => {
        document.dispatchEvent(new Event('visibilitychange'))
      })
      expect(agentApi.fetchAgentRunStatus).toHaveBeenCalledTimes(2)
      await act(async () => {
        window.dispatchEvent(new Event('online'))
      })
      expect(agentApi.fetchAgentRunStatus).toHaveBeenCalledTimes(3)
    })

    it('slows the status checks down after the first minute and gives up after 16 minutes', async () => {
      vi.mocked(agentApi.fetchAgentRunStatus).mockResolvedValue(runningStatus())
      const { result, drop, onError, onBackgroundRunConcluded } = startRound()
      await drop()

      await advance(60_000)
      const callsAfterFirstMinute = vi.mocked(agentApi.fetchAgentRunStatus).mock.calls.length
      expect(callsAfterFirstMinute).toBe(21)
      await advance(15_000)
      expect(vi.mocked(agentApi.fetchAgentRunStatus).mock.calls.length - callsAfterFirstMinute).toBe(3)

      // A round is capped well below this on the server: stop waiting whatever the status says.
      await advance(16 * 60_000)
      expect(result.current.isStreaming).toBe(false)
      expect(result.current.backgroundRun).toBeNull()
      expect(onError).toHaveBeenCalledTimes(1)
      expect(onBackgroundRunConcluded).toHaveBeenCalledWith(expect.objectContaining({ outcome: 'timeout' }))
    })

    it('stops following silently when a new round starts, after stopping the old run on the server', async () => {
      vi.mocked(agentApi.fetchAgentRunStatus).mockResolvedValue(runningStatus())
      const { result, drop, onError, onComplete } = startRound()
      await drop()
      expect(result.current.backgroundRun).toBe('running')
      vi.mocked(agentApi.generateClientRunToken).mockReturnValue('11111111-2222-3333-4444-555555555555')

      act(() => {
        result.current.startStream({ message: 'next round' })
      })

      expect(agentApi.stopAgentRunReliably).toHaveBeenCalledWith({
        agentRunId: 'run-1',
        clientRunToken: RUN_TOKEN,
        keepalive: true,
      })
      expect(result.current.backgroundRun).toBeNull()
      const callsAtRestart = vi.mocked(agentApi.fetchAgentRunStatus).mock.calls.length
      await advance(30_000)
      expect(agentApi.fetchAgentRunStatus).toHaveBeenCalledTimes(callsAtRestart)
      expect(onError).not.toHaveBeenCalled()
      expect(onComplete).not.toHaveBeenCalled()
      expect(result.current.isStreaming).toBe(true)
    })

    it('lets whenStreamClosed wait for the background run instead of the dead connection', async () => {
      vi.mocked(agentApi.fetchAgentRunStatus).mockResolvedValue(runningStatus())
      const { result, controller, drop } = startRound()
      await drop()
      // The dropped connection itself is closed.
      act(() => {
        controller.getCallbacks()?.onClosed?.()
      })
      const settled = vi.fn()
      await act(async () => {
        void result.current.whenStreamClosed(60_000).then(settled)
      })
      expect(settled).not.toHaveBeenCalled()

      vi.mocked(agentApi.fetchAgentRunStatus).mockResolvedValue(idleStatus)
      await advance(3000)
      expect(settled).toHaveBeenCalled()
    })

    describe('stop', () => {
      it('sends the stop by run id and token, stays in stopping, and ends when the server reports the run over', async () => {
        vi.mocked(agentApi.fetchAgentRunStatus).mockResolvedValue(runningStatus())
        const { result, drop, onError, onComplete, onBackgroundRunConcluded } = startRound()
        await drop()

        // The server recorded the stop but is still wrapping the round up.
        await act(async () => {
          await result.current.stop({ keepFileIds: ['ch-typed'] })
        })

        expect(agentApi.stopAgentRunReliably).toHaveBeenCalledWith({
          agentRunId: 'run-1',
          clientRunToken: RUN_TOKEN,
          keepFileIds: ['ch-typed'],
        })
        expect(result.current.isStopping).toBe(true)
        expect(result.current.isStreaming).toBe(true)
        expect(onComplete).not.toHaveBeenCalled()

        vi.mocked(agentApi.fetchAgentRunStatus).mockResolvedValue(idleStatus)
        await advance(3000)

        expect(result.current.isStreaming).toBe(false)
        expect(result.current.isStopping).toBe(false)
        expect(onError).toHaveBeenCalledTimes(1)
        expect(onComplete).toHaveBeenCalledTimes(1)
        expect(onBackgroundRunConcluded).toHaveBeenCalledWith(
          expect.objectContaining({ outcome: 'idle', stopRequested: true }),
        )
      })

      it('asks the status right after the server answered the stop, without waiting for the next poll', async () => {
        vi.mocked(agentApi.fetchAgentRunStatus).mockResolvedValue(runningStatus())
        const { result, drop } = startRound()
        await drop()
        vi.mocked(agentApi.fetchAgentRunStatus).mockResolvedValue(idleStatus)

        await act(async () => {
          await result.current.stop()
        })

        expect(result.current.isStreaming).toBe(false)
      })

      it('keeps waiting when the stop has not reached the server yet', async () => {
        vi.mocked(agentApi.fetchAgentRunStatus).mockResolvedValue(runningStatus())
        vi.mocked(agentApi.stopAgentRunReliably).mockResolvedValue('failed')
        const { result, drop, onComplete } = startRound()
        await drop()
        const callsBeforeStop = vi.mocked(agentApi.fetchAgentRunStatus).mock.calls.length

        await act(async () => {
          await result.current.stop()
        })

        expect(agentApi.fetchAgentRunStatus).toHaveBeenCalledTimes(callsBeforeStop)
        expect(result.current.isStopping).toBe(true)
        expect(onComplete).not.toHaveBeenCalled()
      })

      it('ends the round locally on a second press, without an error', async () => {
        vi.mocked(agentApi.fetchAgentRunStatus).mockResolvedValue(runningStatus())
        const { result, drop, onError, onComplete, onBackgroundRunConcluded } = startRound()
        await drop()
        await act(async () => {
          await result.current.stop()
        })

        await act(async () => {
          await result.current.stop()
        })

        expect(result.current.isStreaming).toBe(false)
        expect(result.current.backgroundRun).toBeNull()
        expect(result.current.error).toBeNull()
        expect(onError).not.toHaveBeenCalled()
        expect(onComplete).toHaveBeenCalledTimes(1)
        expect(onBackgroundRunConcluded).toHaveBeenCalledWith(
          expect.objectContaining({ outcome: 'local', stopRequested: true }),
        )
        expect(agentApi.stopAgentRunReliably).toHaveBeenCalledTimes(1)
        const callsAtEnd = vi.mocked(agentApi.fetchAgentRunStatus).mock.calls.length
        await advance(30_000)
        expect(agentApi.fetchAgentRunStatus).toHaveBeenCalledTimes(callsAtEnd)
      })
    })
  })

  describe('leaving a round behind on purpose stops it on the server', () => {
    function startRound(runId: string | null = 'run-1') {
      const hook = renderHook(
        (props: { projectId: string }) => useAgentStream(props.projectId),
        { initialProps: { projectId: 'test-project-id' } },
      )
      const controller = createMockStreamController()
      act(() => {
        hook.result.current.startStream({ message: 'test' })
      })
      if (runId) {
        act(() => {
          controller.getCallbacks()?.onRunStarted?.(runId, true)
        })
      }
      return { ...hook, controller }
    }
    const departures: Array<[string, (round: ReturnType<typeof startRound>) => void]> = [
      ['unmount', (round) => round.unmount()],
      ['project switch', (round) => round.rerender({ projectId: 'other-project' })],
      ['reset', (round) => act(() => round.result.current.reset())],
      ['a new stream', (round) => act(() => { round.result.current.startStream({ message: 'next' }) })],
    ]

    it.each(departures)('%s with a round in flight sends a keepalive stop before dropping the connection', (_label, leave) => {
      const round = startRound()

      leave(round)

      expect(agentApi.stopAgentRunReliably).toHaveBeenCalledTimes(1)
      expect(agentApi.stopAgentRunReliably).toHaveBeenCalledWith({
        agentRunId: 'run-1',
        clientRunToken: RUN_TOKEN,
        keepalive: true,
      })
      expect(round.controller.mockAbortController.abort).toHaveBeenCalled()
    })

    it('stops by token alone when the response headers have not arrived yet', () => {
      const round = startRound(null)

      round.unmount()

      expect(agentApi.stopAgentRunReliably).toHaveBeenCalledWith({
        agentRunId: null,
        clientRunToken: RUN_TOKEN,
        keepalive: true,
      })
    })

    it.each(departures)('%s sends nothing once the round ended with done', (_label, leave) => {
      const round = startRound()
      act(() => {
        round.controller.getCallbacks()?.onDone?.({ assistant_message_id: 'assistant-1' })
      })

      leave(round)

      expect(agentApi.stopAgentRunReliably).not.toHaveBeenCalled()
    })

    it('sends nothing after a server error frame or a refused send ended the round', () => {
      const failed = startRound()
      act(() => {
        failed.controller.getCallbacks()?.onError?.('Upstream timed out', 'ERR_AGENT_UPSTREAM_TIMEOUT', true)
      })
      failed.unmount()

      const refused = startRound(null)
      act(() => {
        refused.controller.getCallbacks()?.onError?.('Busy', 'ERR_ACCOUNT_RUNS_BUSY', true)
      })
      refused.unmount()

      expect(agentApi.stopAgentRunReliably).not.toHaveBeenCalled()
    })

    it('sends nothing once a dropped round was confirmed over', async () => {
      const round = startRound()
      await act(async () => {
        round.controller.getCallbacks()?.onError?.('Connection lost', 'STREAM_CLOSED', true)
      })
      expect(round.result.current.isStreaming).toBe(false)

      round.unmount()

      expect(agentApi.stopAgentRunReliably).not.toHaveBeenCalled()
    })

    it('stops a round that is being followed in the background', async () => {
      vi.mocked(agentApi.fetchAgentRunStatus).mockResolvedValue({ state: 'busy', run: null })
      const round = startRound()
      await act(async () => {
        round.controller.getCallbacks()?.onError?.('Connection lost', 'STREAM_CLOSED', true)
      })
      expect(round.result.current.backgroundRun).toBe('running')

      round.unmount()

      expect(agentApi.stopAgentRunReliably).toHaveBeenCalledWith({
        agentRunId: 'run-1',
        clientRunToken: RUN_TOKEN,
        keepalive: true,
      })
      const callsAtUnmount = vi.mocked(agentApi.fetchAgentRunStatus).mock.calls.length
      await act(async () => { await vi.advanceTimersByTimeAsync(30_000) })
      expect(agentApi.fetchAgentRunStatus).toHaveBeenCalledTimes(callsAtUnmount)
    })
  })

  describe('attachBackgroundRun (a run this tab did not start)', () => {
    const attachedRun = { agentRunId: 'run-9', clientRunToken: 'aaaaaaaa-bbbb-cccc-dddd-eeeeeeeeeeee', sessionId: 'sess-9' }
    const runningStatus: agentApi.AgentRunStatus = {
      state: 'running',
      run: {
        agent_run_id: 'run-9',
        project_id: 'test-project-id',
        session_id: 'sess-9',
        client_run_token: attachedRun.clientRunToken,
        detached: true,
        stop_requested: false,
        elapsed_ms: 42_000,
      },
    }

    function attach() {
      vi.mocked(agentApi.fetchAgentRunStatus).mockResolvedValue(runningStatus)
      const onStart = vi.fn()
      const onError = vi.fn()
      const onComplete = vi.fn()
      const onBackgroundRunConcluded = vi.fn()
      const hook = renderHook(() =>
        useAgentStream('test-project-id', { onStart, onError, onComplete, onBackgroundRunConcluded }),
      )
      return { ...hook, onStart, onError, onComplete, onBackgroundRunConcluded }
    }

    it('looks like a started round to consumers without making any generation request', async () => {
      const { result, onStart } = attach()

      await act(async () => {
        result.current.attachBackgroundRun(attachedRun)
      })

      expect(agentApi.streamAgentRequest).not.toHaveBeenCalled()
      expect(onStart).toHaveBeenCalledTimes(1)
      expect(result.current.isStreaming).toBe(true)
      expect(result.current.isThinking).toBe(false)
      expect(result.current.backgroundRun).toBe('running')
      expect(result.current.sessionId).toBe('sess-9')
      expect(agentApi.fetchAgentRunStatus).toHaveBeenCalledWith({
        agentRunId: 'run-9',
        clientRunToken: attachedRun.clientRunToken,
      })

      // Steering reaches the run through its session even without a connection.
      await act(async () => {
        await result.current.sendSteeringMessage('make it darker')
      })
      expect(agentApi.sendSteeringRequest).toHaveBeenCalledWith('sess-9', 'make it darker')
    })

    it('ends like a dropped connection once the server reports the run over', async () => {
      const { result, onError, onComplete, onBackgroundRunConcluded } = attach()
      await act(async () => {
        result.current.attachBackgroundRun(attachedRun)
      })

      vi.mocked(agentApi.fetchAgentRunStatus).mockResolvedValue({ state: 'idle', run: null })
      await act(async () => { await vi.advanceTimersByTimeAsync(3000) })

      expect(result.current.isStreaming).toBe(false)
      expect(result.current.backgroundRun).toBeNull()
      expect(onError).toHaveBeenCalledTimes(1)
      expect(onError).toHaveBeenCalledWith(expect.any(String), 'STREAM_CLOSED', true)
      expect(onComplete).toHaveBeenCalledTimes(1)
      expect(onComplete).toHaveBeenCalledWith([], expect.objectContaining({ partial: true, sessionId: 'sess-9' }))
      expect(onBackgroundRunConcluded).toHaveBeenCalledWith(
        expect.objectContaining({ outcome: 'idle', attached: true }),
      )
    })

    it('can be stopped, and is stopped when the panel goes away', async () => {
      const stopped = attach()
      await act(async () => {
        stopped.result.current.attachBackgroundRun(attachedRun)
      })
      await act(async () => {
        await stopped.result.current.stop()
      })
      expect(agentApi.stopAgentRunReliably).toHaveBeenLastCalledWith({
        agentRunId: 'run-9',
        clientRunToken: attachedRun.clientRunToken,
        keepFileIds: [],
      })
      expect(stopped.result.current.isStopping).toBe(true)
      stopped.unmount()
      // stop() is already delivering the stop: leaving does not send a second one.
      expect(agentApi.stopAgentRunReliably).toHaveBeenCalledTimes(1)

      const left = attach()
      await act(async () => {
        left.result.current.attachBackgroundRun(attachedRun)
      })
      left.unmount()
      expect(agentApi.stopAgentRunReliably).toHaveBeenLastCalledWith({
        agentRunId: 'run-9',
        clientRunToken: attachedRun.clientRunToken,
        keepalive: true,
      })
    })

    it('shows a run the server is already stopping as stopping, and leaving sends no second stop', async () => {
      const hook = attach()
      await act(async () => {
        hook.result.current.attachBackgroundRun({ ...attachedRun, stopRequested: true })
      })
      expect(hook.result.current.isStreaming).toBe(true)
      expect(hook.result.current.isStopping).toBe(true)
      hook.unmount()
      expect(agentApi.stopAgentRunReliably).not.toHaveBeenCalled()
    })

    it('stops a round in flight when the author signs out, while the request can still authenticate', async () => {
      const hook = attach()
      await act(async () => {
        hook.result.current.attachBackgroundRun(attachedRun)
      })
      act(() => {
        window.dispatchEvent(new Event(AUTH_BEFORE_LOGOUT_EVENT))
      })
      expect(agentApi.stopAgentRunReliably).toHaveBeenCalledTimes(1)
      expect(agentApi.stopAgentRunReliably).toHaveBeenLastCalledWith({
        agentRunId: 'run-9',
        clientRunToken: attachedRun.clientRunToken,
        keepalive: true,
      })
      // The chat unmounts right after: no second stop.
      hook.unmount()
      expect(agentApi.stopAgentRunReliably).toHaveBeenCalledTimes(1)
    })
  })

})
