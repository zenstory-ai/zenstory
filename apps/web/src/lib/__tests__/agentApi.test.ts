/**
 * Tests for Agent API client with SSE streaming support
 */

import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import {
  streamAgentRequest,
  fetchAgentRunStatus,
  fetchSuggestions,
  generateClientRunToken,
  sendSteeringRequest,
  selectStreamErrorMessage,
  stopAgentRun,
  stopAgentRunReliably,
  STREAM_SILENCE_TIMEOUT_MS,
} from '../agentApi'
import { api, ApiError } from '../apiClient'
import type { SSEEvent } from '../../types'
import { debugContext } from '../debugContext'
import enErrors from '../../../public/locales/en/errors.json'
import zhErrors from '../../../public/locales/zh/errors.json'

// Mock dependencies
vi.mock('../apiClient', async importOriginal => {
  const actual = await importOriginal<typeof import('../apiClient')>()
  return {
    ...actual,
    api: { post: vi.fn() },
  }
})

vi.mock('../errorHandler', () => ({
  translateError: vi.fn((msg: string) => `Translated: ${msg}`),
  toUserErrorMessage: vi.fn((msg: string) => {
    if (!msg || !msg.trim()) {
      return 'Translated: ERR_INTERNAL_SERVER_ERROR'
    }
    return msg.startsWith('ERR_') ? `Translated: ${msg}` : msg
  }),
  resolveApiErrorMessage: vi.fn((payload: unknown, fallback: string) => {
    if (!payload || typeof payload !== 'object') {
      return fallback
    }
    const data = payload as Record<string, unknown>
    const detailObject = data.error_detail && typeof data.error_detail === 'object'
      ? data.error_detail as Record<string, unknown>
      : null
    return (
      (typeof data.error_code === 'string' && data.error_code) ||
      (typeof data.detail === 'string' && data.detail) ||
      (typeof data.error_detail === 'string' && data.error_detail) ||
      (detailObject && typeof detailObject.message === 'string' && detailObject.message) ||
      (detailObject && typeof detailObject.detail === 'string' && detailObject.detail) ||
      (typeof data.message === 'string' && data.message) ||
      fallback
    )
  }),
}))

// Helper to create mock ReadableStream for SSE
function createMockStream(chunks: string[]): ReadableStream<Uint8Array> {
  let index = 0
  return new ReadableStream({
    pull(controller) {
      if (index < chunks.length) {
        const encoder = new TextEncoder()
        controller.enqueue(encoder.encode(chunks[index]))
        index++
      } else {
        controller.close()
      }
    },
  })
}

// Deterministic helper: awaits streamAgentRequest's onClosed finally callback instead of sleeping
function runStream(
  request: Parameters<typeof streamAgentRequest>[0],
  callbacks: Parameters<typeof streamAgentRequest>[1] = {},
): Promise<AbortController> {
  return new Promise((resolve) => {
    const controller = streamAgentRequest(request, {
      ...callbacks,
      onClosed: () => {
        callbacks.onClosed?.()
        resolve(controller)
      },
    })
  })
}

// Helper to extract parseSSEEvent logic for direct testing
function parseSSEEvent(eventString: string): SSEEvent | null {
  const lines = eventString.split('\n')
  let eventType: SSEEvent['type'] = 'content'
  let dataString = ''

  for (const line of lines) {
    if (line.startsWith('event:')) {
      eventType = line.slice(6).trim() as SSEEvent['type']
    } else if (line.startsWith('data:')) {
      dataString = line.slice(5).trim()
    }
  }

  if (!dataString) {
    return null
  }

  try {
    const data = JSON.parse(dataString)
    return { type: eventType, data }
  } catch {
    return { type: eventType, data: { text: dataString } }
  }
}

describe('agentApi', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    vi.spyOn(console, 'log').mockImplementation(() => {})
    vi.spyOn(console, 'error').mockImplementation(() => {})
    localStorage.clear()
    sessionStorage.clear()
    localStorage.setItem('access_token', 'test-access-token')
    localStorage.setItem('refresh_token', 'test-refresh-token')
    localStorage.setItem('zenstory-language', 'en')
  })

  afterEach(() => {
    // Vitest 4's restoreAllMocks only restores vi.spyOn spies, so also reset the
    // vi.fn() module mocks to keep per-test overrides (e.g. getAccessToken) from leaking.
    vi.resetAllMocks()
    vi.restoreAllMocks()
  })

  describe('parseSSEEvent (via streamAgentRequest)', () => {
    it('parses content event correctly', async () => {
      const eventString = 'data: {"text":"Hello"}\n\n'
      const result = parseSSEEvent(eventString)
      expect(result).toEqual({
        type: 'content',
        data: { text: 'Hello' },
      })
    })

    it('parses tool_call event with JSON arguments', () => {
      const eventString =
        'data: {"tool_name":"create_file","arguments":{"path":"test.md","content":"hello"}}\n\n'
      const result = parseSSEEvent(eventString)
      expect(result).not.toBeNull()
      expect(result?.type).toBe('content')
      expect(result?.data).toEqual({
        tool_name: 'create_file',
        arguments: { path: 'test.md', content: 'hello' },
      })
    })

    it('handles malformed JSON gracefully', () => {
      const eventString = 'data: {"text":invalid}\n\n'
      const result = parseSSEEvent(eventString)
      // Malformed JSON becomes plain text
      expect(result).toEqual({
        type: 'content',
        data: { text: '{"text":invalid}' },
      })
    })

    it('parses thinking event with step info', () => {
      const eventString =
        'data: {"message":"Analyzing...","step":"1"}\n\n'
      const result = parseSSEEvent(eventString)
      expect(result).toEqual({
        type: 'content',
        data: { message: 'Analyzing...', step: '1' },
      })
    })

    it('parses event with explicit event type', () => {
      const eventString =
        'event: thinking\ndata: {"message":"Processing..."}\n\n'
      const result = parseSSEEvent(eventString)
      expect(result).toEqual({
        type: 'thinking',
        data: { message: 'Processing...' },
      })
    })

    it('returns null for empty data', () => {
      const eventString = 'event: content\n\n'
      const result = parseSSEEvent(eventString)
      expect(result).toBeNull()
    })

    it('parses tool_result event', () => {
      const eventString =
        'event: tool_result\ndata: {"tool_name":"create_file","status":"success","data":{"file_id":"123"}}\n\n'
      const result = parseSSEEvent(eventString)
      expect(result).toEqual({
        type: 'tool_result',
        data: {
          tool_name: 'create_file',
          status: 'success',
          data: { file_id: '123' },
        },
      })
    })

    it('parses error event with retryable flag', () => {
      const eventString =
        'event: error\ndata: {"message":"Rate limited","code":"RATE_LIMIT","retryable":true}\n\n'
      const result = parseSSEEvent(eventString)
      expect(result).toEqual({
        type: 'error',
        data: {
          message: 'Rate limited',
          code: 'RATE_LIMIT',
          retryable: true,
        },
      })
    })

    it('parses done event metadata', () => {
      const eventString =
        'event: done\ndata: {"assistant_message_id":"msg-1","session_id":"session-1"}\n\n'
      const result = parseSSEEvent(eventString)
      expect(result).toEqual({
        type: 'done',
        data: {
          assistant_message_id: 'msg-1',
          session_id: 'session-1',
        },
      })
    })
  })

  describe('selectStreamErrorMessage', () => {
    const noProgress = {
      message: 'AI 在本轮反复读取同一份资料，已先停下。',
      code: 'ERR_AGENT_TOOL_FAILURE_LIMIT',
      retryable: false,
      reason: 'no_progress',
    }

    it('shows the server stop explanation when the frame carries a reason', () => {
      expect(selectStreamErrorMessage(noProgress, 'zh')).toBe(noProgress.message)
    })

    it('shows the server explanation for tool-failure and no-progress codes without a reason', () => {
      expect(
        selectStreamErrorMessage({ message: '这一步连续几次都没做成', code: 'ERR_AGENT_TOOL_FAILURE_LIMIT' }, 'zh-CN'),
      ).toBe('这一步连续几次都没做成')
      expect(
        selectStreamErrorMessage({ message: '一直在翻看同样的资料', code: 'ERR_AGENT_NO_PROGRESS' }, 'zh'),
      ).toBe('一直在翻看同样的资料')
    })

    it('falls back to the localized code when the server message is empty', () => {
      expect(
        selectStreamErrorMessage({ message: '  ', code: 'ERR_AGENT_NO_PROGRESS', reason: 'no_progress' }, 'zh'),
      ).toBe('ERR_AGENT_NO_PROGRESS')
    })

    it('keeps code-based copy in non-Simplified UI including zh-TW (server explanations are Simplified Chinese only)', () => {
      expect(selectStreamErrorMessage(noProgress, 'en')).toBe('ERR_AGENT_TOOL_FAILURE_LIMIT')
      expect(selectStreamErrorMessage(noProgress, 'zh-TW')).toBe('ERR_AGENT_TOOL_FAILURE_LIMIT')
      expect(selectStreamErrorMessage(noProgress, 'zh-HK')).toBe('ERR_AGENT_TOOL_FAILURE_LIMIT')
      expect(selectStreamErrorMessage(noProgress, 'zh-Hant')).toBe('ERR_AGENT_TOOL_FAILURE_LIMIT')
      expect(selectStreamErrorMessage(noProgress, 'ja')).toBe('ERR_AGENT_TOOL_FAILURE_LIMIT')
      expect(selectStreamErrorMessage(noProgress, 'ko')).toBe('ERR_AGENT_TOOL_FAILURE_LIMIT')
    })

    it('never surfaces raw messages for other error codes', () => {
      expect(
        selectStreamErrorMessage({ message: 'upstream 502 from deepseek', code: 'ERR_AGENT_UPSTREAM_UNAVAILABLE' }, 'zh'),
      ).toBe('ERR_AGENT_UPSTREAM_UNAVAILABLE')
    })

    it('defines fixed bilingual copy for a routing failure before agent execution', () => {
      expect(zhErrors.ERR_AGENT_ROUTING_FAILED).toBe(
        '这次没能处理你的要求，作品没有改动。可以稍后重试。',
      )
      expect(enErrors.ERR_AGENT_ROUTING_FAILED).toBe(
        "We couldn't process your request this time, and your work wasn't changed. You can try again later.",
      )
      expect(selectStreamErrorMessage({
        message: 'private parser detail',
        code: 'ERR_AGENT_ROUTING_FAILED',
        retryable: true,
      }, 'zh')).toBe('ERR_AGENT_ROUTING_FAILED')
    })

    it('uses the message when there is no ERR_ code, and a generic code when there is nothing', () => {
      expect(selectStreamErrorMessage({ message: 'Rate limited', code: 'RATE_LIMIT' }, 'zh')).toBe('Rate limited')
      expect(selectStreamErrorMessage({}, 'zh')).toBe('ERR_INTERNAL_SERVER_ERROR')
    })
  })

  describe('streamAgentRequest', () => {
    it('passes a retryable routing failure without inventing a quota refund', async () => {
      const onError = vi.fn()
      const onQuotaRefunded = vi.fn()
      vi.stubGlobal('fetch', vi.fn().mockResolvedValue({
        ok: true,
        status: 200,
        body: createMockStream([
          'event: error\ndata: {"message":"private parser detail","code":"ERR_AGENT_ROUTING_FAILED","retryable":true}\n\n',
        ]),
      }))

      await runStream({ project_id: 'test-project', message: 'test' }, { onError, onQuotaRefunded })

      expect(onError).toHaveBeenCalledWith(
        'Translated: ERR_AGENT_ROUTING_FAILED',
        'ERR_AGENT_ROUTING_FAILED',
        true,
      )
      expect(onQuotaRefunded).not.toHaveBeenCalled()
    })

    it('passes the compaction step and the compacted summary through', async () => {
      const onThinking = vi.fn()
      const onHistoryCompacted = vi.fn()
      vi.stubGlobal('fetch', vi.fn().mockResolvedValue({
        ok: true,
        status: 200,
        body: createMockStream([
          'event: thinking\ndata: {"message":"正在压缩对话…","step":"history_compaction"}\n\n',
          'event: history_compacted\ndata: {"summary":"交接摘要"}\n\n',
          'event: done\ndata: {"assistant_message_id":"m-1"}\n\n',
        ]),
      }))

      await runStream({ project_id: 'test-project', message: 'test' }, { onThinking, onHistoryCompacted })

      expect(onThinking).toHaveBeenCalledWith('正在压缩对话…', 'history_compaction')
      expect(onHistoryCompacted).toHaveBeenCalledWith('交接摘要')
    })

    it('reports steering the model never saw from done and error frames, before the terminal callback', async () => {
      for (const frame of [
        `event: done\ndata: ${JSON.stringify({ assistant_message_id: 'm-1', unconsumed_steering: [{ id: 'steer-1', content: '结尾别大团圆' }, { id: 'steer-2', content: '  ' }] })}\n\n`,
        `event: error\ndata: ${JSON.stringify({ message: 'x', code: 'ERR_INTERNAL_SERVER_ERROR', unconsumed_steering: [{ id: 'steer-1', content: '结尾别大团圆' }] })}\n\n`,
      ]) {
        const order: string[] = []
        const onUnconsumedSteering = vi.fn((texts: string[]) => order.push(`steering:${texts.join('|')}`))
        const onDone = vi.fn(() => order.push('done'))
        const onError = vi.fn(() => order.push('error'))
        vi.stubGlobal('fetch', vi.fn().mockResolvedValue({
          ok: true,
          status: 200,
          body: createMockStream([frame]),
        }))

        await runStream({ project_id: 'test-project', message: 'test' }, { onUnconsumedSteering, onDone, onError })

        expect(onUnconsumedSteering).toHaveBeenCalledTimes(1)
        expect(onUnconsumedSteering).toHaveBeenCalledWith(['结尾别大团圆'])
        expect(order[0]).toBe('steering:结尾别大团圆')
        expect(order).toHaveLength(2)
      }
    })

    it('does not report unseen steering when the terminal frame has none', async () => {
      const onUnconsumedSteering = vi.fn()
      vi.stubGlobal('fetch', vi.fn().mockResolvedValue({
        ok: true,
        status: 200,
        body: createMockStream(['event: done\ndata: {"assistant_message_id":"m-1"}\n\n']),
      }))

      await runStream({ project_id: 'test-project', message: 'test' }, { onUnconsumedSteering })

      expect(onUnconsumedSteering).not.toHaveBeenCalled()
    })

    it('passes done.charged (true and false) through onDone without inventing a refund frame', async () => {
      for (const charged of [true, false]) {
        const onDone = vi.fn()
        const onQuotaRefunded = vi.fn()
        vi.stubGlobal('fetch', vi.fn().mockResolvedValue({
          ok: true,
          status: 200,
          body: createMockStream([
            `event: done\ndata: ${JSON.stringify({ stop_reason: 'user_stopped', charged, produced_output: false, assistant_message_id: 'm-stop' })}\n\n`,
          ]),
        }))

        await runStream({ project_id: 'test-project', message: 'test' }, { onDone, onQuotaRefunded })

        expect(onDone).toHaveBeenCalledWith(
          expect.objectContaining({
            stop_reason: 'user_stopped',
            charged,
            produced_output: false,
            assistant_message_id: 'm-stop',
          }),
        )
        expect(onQuotaRefunded).not.toHaveBeenCalled()
      }
    })

    it('reports a refund only when the backend sends quota_refunded after the terminal frame', async () => {
      const onError = vi.fn()
      const onQuotaRefunded = vi.fn()
      vi.stubGlobal('fetch', vi.fn().mockResolvedValue({
        ok: true,
        status: 200,
        body: createMockStream([
          'event: error\ndata: {"message":"x","code":"ERR_AGENT_UPSTREAM_UNAVAILABLE","retryable":true}\n\n',
          'event: quota_refunded\ndata: {"refunded":true,"kind":"error"}\n\n',
        ]),
      }))

      await runStream({ project_id: 'test-project', message: 'test' }, { onError, onQuotaRefunded })

      expect(onError).toHaveBeenCalledTimes(1)
      expect(onQuotaRefunded).toHaveBeenCalledWith('error', [])
    })

    it('passes on the blank files a refunded stop removed, and the stop facts on done', async () => {
      const onQuotaRefunded = vi.fn()
      const onDone = vi.fn()
      vi.stubGlobal('fetch', vi.fn().mockResolvedValue({
        ok: true,
        status: 200,
        body: createMockStream([
          'event: done\ndata: {"assistant_message_id":"m-1","stop_reason":"user_stopped","produced_output":false}\n\n',
          'event: quota_refunded\ndata: {"refunded":true,"kind":"stopped","removed_files":[{"id":"f-1","title":"第1章"},{"bad":1}]}\n\n',
        ]),
      }))

      await runStream({ project_id: 'test-project', message: 'test' }, { onQuotaRefunded, onDone })

      expect(onDone).toHaveBeenCalledWith(expect.objectContaining({
        assistant_message_id: 'm-1',
        stop_reason: 'user_stopped',
        produced_output: false,
      }))
      expect(onQuotaRefunded).toHaveBeenCalledWith('stopped', [{ id: 'f-1', title: '第1章' }])
    })

    it('sends structured ui_action in /api/v1/agent/stream body when specified', async () => {
      const fetchMock = vi.fn().mockResolvedValue({
        ok: true,
        status: 200,
        body: createMockStream(['event: done\ndata: {}\n\n']),
      })
      vi.stubGlobal('fetch', fetchMock)

      await runStream(
        {
          project_id: 'test-project',
          message: '给第一章去AI味',
          selected_text: '选中段落',
          ui_action: 'natural_polish',
          metadata: { current_file_id: 'file-1', entry: 'editor_natural_polish' },
        },
        {},
      )

      const init = fetchMock.mock.calls[0]?.[1] as { body?: string }
      expect(JSON.parse(init.body || '{}')).toMatchObject({
        project_id: 'test-project',
        selected_text: '选中段落',
        ui_action: 'natural_polish',
        metadata: { current_file_id: 'file-1', entry: 'editor_natural_polish' },
      })
    })

    it('attaches detected viewport is_mobile to /api/v1/agent/stream metadata unless explicitly set', async () => {
      const fetchMock = vi.fn().mockImplementation(async () => ({
        ok: true,
        status: 200,
        body: createMockStream(['event: done\ndata: {}\n\n']),
      }))
      vi.stubGlobal('fetch', fetchMock)

      const originalMatchMedia = window.matchMedia
      try {
        window.matchMedia = vi.fn().mockReturnValue({ matches: true }) as unknown as typeof window.matchMedia
        await runStream({ project_id: 'test-project', message: 'mobile msg' }, {})
        const mobileBody = JSON.parse(((fetchMock.mock.calls[0]?.[1] as { body?: string }).body) || '{}')
        expect(mobileBody.metadata.is_mobile).toBe(true)

        window.matchMedia = vi.fn().mockReturnValue({ matches: false }) as unknown as typeof window.matchMedia
        await runStream({ project_id: 'test-project', message: 'desktop msg' }, {})
        const desktopBody = JSON.parse(((fetchMock.mock.calls[1]?.[1] as { body?: string }).body) || '{}')
        expect(desktopBody.metadata.is_mobile).toBe(false)

        // Explicit caller boolean wins over matchMedia.
        await runStream(
          { project_id: 'test-project', message: 'override msg', metadata: { is_mobile: true } },
          {},
        )
        const overrideBody = JSON.parse(((fetchMock.mock.calls[2]?.[1] as { body?: string }).body) || '{}')
        expect(overrideBody.metadata.is_mobile).toBe(true)
      } finally {
        window.matchMedia = originalMatchMedia
      }
    })

    it.each(['no_progress', 'no_change', 'stopped'])(
      'maps a %s refund and ignores frames that do not claim a refund',
      async (kind) => {
        const onQuotaRefunded = vi.fn()
        vi.stubGlobal('fetch', vi.fn().mockResolvedValue({
          ok: true,
          status: 200,
          body: createMockStream([
            'event: done\ndata: {}\n\n',
            `event: quota_refunded\ndata: {"refunded":false,"kind":"${kind}"}\n\n`,
            `event: quota_refunded\ndata: {"refunded":true,"kind":"${kind}"}\n\n`,
          ]),
        }))

        await runStream({ project_id: 'test-project', message: 'test' }, { onQuotaRefunded })

        expect(onQuotaRefunded).toHaveBeenCalledTimes(1)
        expect(onQuotaRefunded).toHaveBeenCalledWith(kind, [])
      },
    )

    it('reports the connection closed only after the last frame after done', async () => {
      const order: string[] = []
      vi.stubGlobal('fetch', vi.fn().mockResolvedValue({
        ok: true,
        status: 200,
        body: createMockStream([
          'event: done\ndata: {"stop_reason":"user_stopped","produced_output":false}\n\n',
          'event: quota_refunded\ndata: {"refunded":true,"kind":"stopped"}\n\n',
        ]),
      }))

      await runStream({ project_id: 'test-project', message: 'test' }, {
        onDone: () => order.push('done'),
        onQuotaRefunded: () => order.push('refunded'),
        onClosed: () => order.push('closed'),
      })

      expect(order).toEqual(['done', 'refunded', 'closed'])
    })

    it('reports the connection closed when the request is aborted', async () => {
      const onClosed = vi.fn()
      vi.stubGlobal('fetch', vi.fn((_url: string, init: RequestInit) => new Promise((_resolve, reject) => {
        const abortErr = Object.assign(new Error('aborted'), { name: 'AbortError' })
        if (init.signal?.aborted) {
          reject(abortErr)
          return
        }
        init.signal?.addEventListener('abort', () => reject(abortErr))
      })))

      let resolveClosed!: () => void
      const closed = new Promise<void>(resolve => { resolveClosed = resolve })
      const controller = streamAgentRequest(
        { project_id: 'test-project', message: 'test' },
        { onClosed: () => { onClosed(); resolveClosed() } },
      )
      controller.abort()
      await closed

      expect(onClosed).toHaveBeenCalledTimes(1)
    })

    it('hands the run id from X-Agent-Run-ID to onRunStarted so the run can be stopped', async () => {
      const onRunStarted = vi.fn()
      vi.stubGlobal('fetch', vi.fn().mockResolvedValue({
        ok: true,
        status: 200,
        body: createMockStream(['event: done\ndata: {}\n\n']),
        headers: { get: (name: string) => (name === 'X-Agent-Run-ID' ? 'run-42' : null) },
      }))

      await runStream({ project_id: 'test-project', message: 'test' }, { onRunStarted })

      // No X-Agent-Detach (older server, or the switch is off): the run ends with its connection.
      expect(onRunStarted).toHaveBeenCalledWith('run-42', false)
    })

    it('reports that the server keeps the run alive after a disconnect (X-Agent-Detach: 1)', async () => {
      const onRunStarted = vi.fn()
      vi.stubGlobal('fetch', vi.fn().mockResolvedValue({
        ok: true,
        status: 200,
        body: createMockStream(['event: done\ndata: {}\n\n']),
        headers: {
          get: (name: string) => ({ 'X-Agent-Run-ID': 'run-42', 'X-Agent-Detach': '1' })[name] ?? null,
        },
      }))

      await runStream({ project_id: 'test-project', message: 'test' }, { onRunStarted })

      expect(onRunStarted).toHaveBeenCalledWith('run-42', true)
    })

    it('reports that the server began answering even when the response names no run, and not for a refusal', async () => {
      const onResponseStarted = vi.fn()
      const onRunStarted = vi.fn()
      vi.stubGlobal('fetch', vi.fn().mockResolvedValue({
        ok: true,
        status: 200,
        body: createMockStream(['event: done\ndata: {}\n\n']),
        headers: { get: () => null },
      }))
      await runStream({ project_id: 'test-project', message: 'test' }, { onResponseStarted, onRunStarted })
      // The caller can tell "the server answered and ends rounds on disconnect" from "no answer".
      expect(onResponseStarted).toHaveBeenCalledTimes(1)
      expect(onResponseStarted).toHaveBeenCalledWith(false)
      expect(onRunStarted).not.toHaveBeenCalled()

      onResponseStarted.mockClear()
      vi.stubGlobal('fetch', vi.fn().mockResolvedValue({
        ok: false,
        status: 409,
        json: async () => ({ error_code: 'ERR_ACCOUNT_RUNS_BUSY', detail: 'busy' }),
        headers: { get: () => null },
      }))
      await runStream({ project_id: 'test-project', message: 'test' }, { onResponseStarted, onError: vi.fn() })
      expect(onResponseStarted).not.toHaveBeenCalled()
    })

    it('declares the detach contract and sends the caller\'s run token on every stream request', async () => {
      const mockFetch = vi.fn().mockImplementation(async () => ({
        ok: true,
        status: 200,
        body: createMockStream(['event: done\ndata: {}\n\n']),
      }))
      vi.stubGlobal('fetch', mockFetch)
      const token = generateClientRunToken()

      await new Promise<void>((resolve) => {
        streamAgentRequest({ project_id: 'test-project', message: 'test' }, { onClosed: resolve }, { clientRunToken: token })
      })
      // A caller that does not bring a token still gets one the server accepts.
      await runStream({ project_id: 'test-project', message: 'test' }, {})

      const firstHeaders = mockFetch.mock.calls[0][1].headers
      expect(firstHeaders['X-Client-Detach-Contract']).toBe('1')
      expect(firstHeaders['X-Client-Run-Token']).toBe(token)
      const secondHeaders = mockFetch.mock.calls[1][1].headers
      expect(secondHeaders['X-Client-Detach-Contract']).toBe('1')
      expect(secondHeaders['X-Client-Run-Token']).toMatch(/^[0-9a-f-]{16,64}$/)
      expect(secondHeaders['X-Client-Run-Token']).not.toBe(token)
    })

    it('generates run tokens the server accepts even without crypto.randomUUID', () => {
      expect(generateClientRunToken()).toMatch(/^[0-9a-f-]{16,64}$/)
      // Insecure contexts and older browsers have crypto without randomUUID.
      vi.stubGlobal('crypto', {})
      const fallback = [generateClientRunToken(), generateClientRunToken()]
      vi.unstubAllGlobals()
      for (const token of fallback) expect(token).toMatch(/^[0-9a-f-]{16,64}$/)
      expect(fallback[0]).not.toBe(fallback[1])
    })

    it('sends a distinct trace id per round without crypto.randomUUID', async () => {
      const mockFetch = vi.fn().mockImplementation(async () => ({
        ok: true,
        status: 200,
        body: createMockStream(['event: done\ndata: {}\n\n']),
      }))
      vi.stubGlobal('fetch', mockFetch)
      vi.stubGlobal('crypto', { getRandomValues: crypto.getRandomValues.bind(crypto) })

      await runStream({ project_id: 'test-project', message: 'one' }, {})
      await runStream({ project_id: 'test-project', message: 'two' }, {})
      vi.unstubAllGlobals()

      const [first, second] = mockFetch.mock.calls.map(([, init]) => init.headers['X-Trace-ID'])
      expect(first).toMatch(/^[0-9a-f]+-[0-9a-f]{16}$/)
      expect(second).not.toBe(first)
    })

    it('declares the stop contract on every stream request', async () => {
      const mockFetch = vi.fn().mockResolvedValue({
        ok: true,
        status: 200,
        body: createMockStream(['event: done\ndata: {}\n\n']),
      })
      vi.stubGlobal('fetch', mockFetch)

      await runStream({ project_id: 'test-project', message: 'test' }, {})

      expect(mockFetch.mock.calls[0][1].headers['X-Client-Stop-Contract']).toBe('1')
    })

    it('passes session_id in stream request body when provided', async () => {
      const mockFetch = vi.fn().mockResolvedValue({
        ok: true,
        status: 200,
        body: createMockStream([]),
      })
      vi.stubGlobal('fetch', mockFetch)

      await runStream(
        { project_id: 'test-project', message: 'test', session_id: 'session-123' },
        {}
      )

      const [, options] = mockFetch.mock.calls[0]
      const body = JSON.parse(options.body)
      expect(body.session_id).toBe('session-123')
    })

    it('passes selected_skill_ids in stream request body only when non-empty', async () => {
      const mockFetch = vi.fn().mockResolvedValue({
        ok: true,
        status: 200,
        body: createMockStream([]),
      })
      vi.stubGlobal('fetch', mockFetch)

      await Promise.all([
        runStream({ project_id: 'test-project', message: 'test', selected_skill_ids: ['s1', 's2'] }),
        runStream({ project_id: 'test-project', message: 'test', selected_skill_ids: [] }),
      ])

      expect(JSON.parse(mockFetch.mock.calls[0][1].body).selected_skill_ids).toEqual(['s1', 's2'])
      expect(JSON.parse(mockFetch.mock.calls[1][1].body)).not.toHaveProperty('selected_skill_ids')
    })

    it('calls onContent for each content chunk', async () => {
      const onContent = vi.fn()
      const mockStream = createMockStream([
        'event: content\ndata: {"text":"Hello "}\n\n',
        'event: content\ndata: {"text":"World"}\n\n',
      ])

      const mockFetch = vi.fn().mockResolvedValue({
        ok: true,
        status: 200,
        body: mockStream,
      })
      vi.stubGlobal('fetch', mockFetch)

      await runStream(
        { project_id: 'test-project', message: 'test' },
        { onContent }
      )

      expect(onContent).toHaveBeenCalledTimes(2)
      expect(onContent).toHaveBeenNthCalledWith(1, 'Hello ', undefined)
      expect(onContent).toHaveBeenNthCalledWith(2, 'World', undefined)
    })

    it('calls onToolCall with parsed arguments', async () => {
      const onToolCall = vi.fn()
      const mockStream = createMockStream([
        'event: tool_call\ndata: {"tool_name":"create_file","arguments":{"path":"test.md","content":"hello"}}\n\n',
      ])

      const mockFetch = vi.fn().mockResolvedValue({
        ok: true,
        status: 200,
        body: mockStream,
      })
      vi.stubGlobal('fetch', mockFetch)

      await runStream(
        { project_id: 'test-project', message: 'test' },
        { onToolCall }
      )

      expect(onToolCall).toHaveBeenCalledTimes(1)
      expect(onToolCall).toHaveBeenCalledWith('create_file', {
        path: 'test.md',
        content: 'hello',
      })
    })

    it('calls onToolResult with status and data', async () => {
      const onToolResult = vi.fn()
      const mockStream = createMockStream([
        'event: tool_result\ndata: {"tool_name":"create_file","status":"success","data":{"file_id":"123"}}\n\n',
      ])

      const mockFetch = vi.fn().mockResolvedValue({
        ok: true,
        status: 200,
        body: mockStream,
      })
      vi.stubGlobal('fetch', mockFetch)

      await runStream(
        { project_id: 'test-project', message: 'test' },
        { onToolResult }
      )

      expect(onToolResult).toHaveBeenCalledWith(
        'create_file',
        'success',
        { file_id: '123' },
        undefined
      )
    })

    it('passes tool_use_id to tool callbacks when present', async () => {
      const onToolCall = vi.fn()
      const onToolResult = vi.fn()
      const mockStream = createMockStream([
        'event: tool_call\ndata: {"tool_use_id":"tool-123","tool_name":"update_project","arguments":{"tasks":[]}}\n\n',
        'event: tool_result\ndata: {"tool_use_id":"tool-123","tool_name":"update_project","status":"success","data":{"ok":true}}\n\n',
      ])

      const mockFetch = vi.fn().mockResolvedValue({
        ok: true,
        status: 200,
        body: mockStream,
      })
      vi.stubGlobal('fetch', mockFetch)

      await runStream(
        { project_id: 'test-project', message: 'test' },
        { onToolCall, onToolResult }
      )

      expect(onToolCall).toHaveBeenCalledWith(
        'update_project',
        { tasks: [] },
        'tool-123'
      )
      expect(onToolResult).toHaveBeenCalledWith(
        'update_project',
        'success',
        { ok: true },
        undefined,
        'tool-123'
      )
    })

    it('passes file metadata on file_edit_start/file_edit_end when provided', async () => {
      const onFileEditStart = vi.fn()
      const onFileEditEnd = vi.fn()
      const mockStream = createMockStream([
        'event: file_edit_start\ndata: {"file_id":"file-1","title":"Chapter 1","total_edits":2,"file_type":"outline"}\n\n',
        'event: file_edit_end\ndata: {"file_id":"file-1","edits_applied":2,"new_length":123,"file_type":"outline","title":"Chapter 1"}\n\n',
      ])

      const mockFetch = vi.fn().mockResolvedValue({
        ok: true,
        status: 200,
        body: mockStream,
      })
      vi.stubGlobal('fetch', mockFetch)

      await runStream(
        { project_id: 'test-project', message: 'test' },
        { onFileEditStart, onFileEditEnd }
      )

      expect(onFileEditStart).toHaveBeenCalledWith('file-1', 'Chapter 1', 2, 'outline')
      expect(onFileEditEnd).toHaveBeenCalledWith(
        'file-1',
        2,
        undefined,
        undefined,
        'outline',
        'Chapter 1',
        {
          failedCount: 0,
          partialSuccess: false,
          allFailed: false,
          warnings: [],
        }
      )
    })

    it('passes contentChanged on slim file_edit_end payloads and created_at on done', async () => {
      const onFileEditEnd = vi.fn()
      const onDone = vi.fn()
      const mockStream = createMockStream([
        'event: file_edit_end\ndata: {"file_id":"file-2","edits_applied":1,"content_changed":true,"file_type":"draft","title":"Chapter 2"}\n\n',
        'event: done\ndata: {"assistant_message_id":"msg-99","created_at":"2026-12-06T03:00:00Z","session_id":"sess-9"}\n\n',
      ])

      vi.stubGlobal('fetch', vi.fn().mockResolvedValue({
        ok: true,
        status: 200,
        body: mockStream,
      }))

      await runStream(
        { project_id: 'test-project', message: 'test' },
        { onFileEditEnd, onDone }
      )

      expect(onFileEditEnd).toHaveBeenCalledWith(
        'file-2',
        1,
        undefined,
        undefined,
        'draft',
        'Chapter 2',
        {
          failedCount: 0,
          partialSuccess: false,
          allFailed: false,
          warnings: [],
          contentChanged: true,
        }
      )
      expect(onDone).toHaveBeenCalledWith({
        assistant_message_id: 'msg-99',
        created_at: '2026-12-06T03:00:00Z',
        session_id: 'sess-9',
      })
    })

    it('handles abort signal correctly', async () => {
      const onError = vi.fn()
      const mockFetch = vi.fn().mockImplementation(
        (_url: string, init?: RequestInit) =>
          new Promise((_, reject) => {
            const abortErr = Object.assign(new Error('The user aborted a request.'), { name: 'AbortError' })
            if (init?.signal?.aborted) {
              reject(abortErr)
              return
            }
            init?.signal?.addEventListener('abort', () => reject(abortErr))
          })
      )
      vi.stubGlobal('fetch', mockFetch)

      let resolveClosed!: () => void
      const closed = new Promise<void>(resolve => { resolveClosed = resolve })
      const controller = streamAgentRequest(
        { project_id: 'test-project', message: 'test' },
        { onError, onClosed: resolveClosed }
      )

      // Abort immediately
      controller.abort()
      await closed

      // Should NOT call onError for abort
      expect(onError).not.toHaveBeenCalled()
    })

    it.each(["\n\n", ""])("keeps confirmed partial delivery in the existing error for SSE suffix %j", async suffix => {
      const onError = vi.fn()
      const payload = { message: 'Upstream timed out', code: 'ERR_AGENT_UPSTREAM_TIMEOUT', retryable: true,
        written_files: [{ id: 'filled', title: 'Lin Zhou', words: 120 }],
        unwritten_files: [{ id: 'empty', title: 'Zhou Nian' }] }
      vi.stubGlobal('fetch', vi.fn().mockResolvedValue({ ok: true,
        body: createMockStream([`event: error\ndata: ${JSON.stringify(payload)}${suffix}`]) }))
      streamAgentRequest({ project_id: 'test-project', message: 'Write two character sheets' }, { onError })
      await vi.waitFor(() => expect(onError).toHaveBeenCalledTimes(1))
      expect(onError.mock.calls[0][0]).toContain('Lin Zhou')
      expect(onError.mock.calls[0][0]).toContain('Zhou Nian')
      expect(onError.mock.calls[0][0]).toContain('120')
      expect(onError.mock.calls[0].slice(1)).toEqual(['ERR_AGENT_UPSTREAM_TIMEOUT', true])
      expect(vi.mocked(fetch)).toHaveBeenCalledTimes(1)
    })

    it.each(['empty_file_correction', 'tool_call'])('passes the unfinished and removed files of a %s stop to the exhaustion callback', async (layer) => {
      const onIterationExhausted = vi.fn()
      const payload = { layer, iterations_used: 2, max_iterations: 2, reason: 'internal',
        last_agent: 'writer', unfinished_files: [{ id: 'kept', title: 'Chapter 1' }],
        rolled_back_files: [{ id: 'gone', title: 'Chapter 2' }] }
      vi.stubGlobal('fetch', vi.fn().mockResolvedValue({ ok: true,
        body: createMockStream([`event: iteration_exhausted\ndata: ${JSON.stringify(payload)}\n\n`]) }))
      streamAgentRequest({ project_id: 'test-project', message: 'Write two chapters' }, { onIterationExhausted })
      await vi.waitFor(() => expect(onIterationExhausted).toHaveBeenCalledTimes(1))
      expect(onIterationExhausted).toHaveBeenCalledWith(layer, 2, 2, 'internal', 'writer', undefined,
        { unfinishedFiles: ['Chapter 1'], rolledBackFiles: ['Chapter 2'], rolledBackFileIds: ['gone'] })
    })

    it('passes the chapters whose rewrite was not saved to the exhaustion callback', async () => {
      const onIterationExhausted = vi.fn()
      const payload = { layer: 'chapter_replacement_unsaved', iterations_used: 2, max_iterations: 12, reason: 'internal',
        unsaved_files: [{ id: 'kept', title: 'Chapter 3' }] }
      vi.stubGlobal('fetch', vi.fn().mockResolvedValue({ ok: true,
        body: createMockStream([`event: iteration_exhausted\ndata: ${JSON.stringify(payload)}\n\n`]) }))
      streamAgentRequest({ project_id: 'test-project', message: 'Rewrite chapter 3' }, { onIterationExhausted })
      await vi.waitFor(() => expect(onIterationExhausted).toHaveBeenCalledTimes(1))
      expect(onIterationExhausted).toHaveBeenCalledWith('chapter_replacement_unsaved', 2, 12, 'internal', undefined, undefined,
        { unsavedFiles: ['Chapter 3'] })
    })

    it('passes whether a closing reply was delivered to the exhaustion callback', async () => {
      const onIterationExhausted = vi.fn()
      const payload = { layer: 'tool_call', iterations_used: 9, max_iterations: 120, reason: 'internal', limit: 'wall_clock',
        saved_files: true, closing_reply: false }
      vi.stubGlobal('fetch', vi.fn().mockResolvedValue({ ok: true,
        body: createMockStream([`event: iteration_exhausted\ndata: ${JSON.stringify(payload)}\n\n`]) }))
      streamAgentRequest({ project_id: 'test-project', message: 'Write chapter 3' }, { onIterationExhausted })
      await vi.waitFor(() => expect(onIterationExhausted).toHaveBeenCalledTimes(1))
      expect(onIterationExhausted).toHaveBeenCalledWith('tool_call', 9, 120, 'internal', undefined, 'wall_clock',
        { savedFiles: true, closingReply: false })
    })

    it('calls onError on network failure', async () => {
      const onError = vi.fn()
      const mockFetch = vi.fn().mockRejectedValue(new Error('Network error'))
      vi.stubGlobal('fetch', mockFetch)

      await runStream(
        { project_id: 'test-project', message: 'test' },
        { onError }
      )

      expect(onError).toHaveBeenCalledWith(
        expect.not.stringContaining('Network error'),
        'STREAM_ERROR',
        true
      )
    })

    it('handles 401 with token refresh retry', async () => {
      localStorage.setItem('access_token', 'old-token')
      localStorage.setItem('refresh_token', 'old-refresh-token')

      const mockStream = createMockStream([
        'event: content\ndata: {"text":"Success"}\n\n',
      ])

      const mockFetch = vi.fn().mockImplementation((input: RequestInfo | URL) => {
        const url = String(input)
        if (url.includes('/api/auth/refresh')) {
          return Promise.resolve({
            ok: true,
            status: 200,
            json: async () => ({
              access_token: 'rotated-token',
              refresh_token: 'rotated-refresh-token',
              user: { id: 'user-1' },
            }),
          })
        }
        if (mockFetch.mock.calls.length === 1) {
          return Promise.resolve({
            ok: false,
            status: 401,
            json: async () => ({ detail: 'Unauthorized' }),
          })
        }
        return Promise.resolve({
          ok: true,
          status: 200,
          body: mockStream,
        })
      })
      vi.stubGlobal('fetch', mockFetch)

      const onContent = vi.fn()
      await runStream(
        { project_id: 'test-project', message: 'test' },
        { onContent }
      )

      expect(mockFetch).toHaveBeenCalledTimes(3)
      expect(String(mockFetch.mock.calls[1]?.[0])).toContain('/api/auth/refresh')
      expect(onContent).toHaveBeenCalledWith('Success', undefined)
    })

    it('calls onError when token refresh fails', async () => {
      localStorage.setItem('refresh_token', 'failing-stream-refresh-token')
      const logoutReasons: string[] = []
      const onLogout = (event: Event) => {
        logoutReasons.push((event as CustomEvent<{ reason: string }>).detail.reason)
      }
      window.addEventListener('auth:logout', onLogout)

      const mockFetch = vi.fn().mockImplementation((input: RequestInfo | URL) => {
        if (String(input).includes('/api/auth/refresh')) {
          return Promise.resolve({
            ok: false,
            status: 503,
            json: async () => ({ detail: 'Unavailable' }),
          })
        }
        return Promise.resolve({
          ok: false,
          status: 401,
          json: async () => ({ detail: 'Unauthorized' }),
        })
      })
      vi.stubGlobal('fetch', mockFetch)

      const onError = vi.fn()
      await runStream(
        { project_id: 'test-project', message: 'test' },
        { onError }
      )
      window.removeEventListener('auth:logout', onLogout)

      expect(logoutReasons).toContain('agent_auth_failed')
      expect(onError).toHaveBeenCalledWith(
        'Translated: ERR_AUTH_TOKEN_INVALID',
        'AUTH_ERROR',
        false
      )
    })

    it('handles non-200 responses', async () => {
      const mockFetch = vi.fn().mockResolvedValue({
        ok: false,
        status: 500,
        json: async () => ({ detail: 'Internal Server Error' }),
      })
      vi.stubGlobal('fetch', mockFetch)

      const onError = vi.fn()
      await runStream(
        { project_id: 'test-project', message: 'test' },
        { onError }
      )

      expect(onError).toHaveBeenCalledWith(
        'Internal Server Error',
        'HTTP_ERROR',
        false
      )
    })

    it('propagates backend error_code for non-200 responses', async () => {
      const mockFetch = vi.fn().mockResolvedValue({
        ok: false,
        status: 402,
        json: async () => ({
          detail: 'ERR_QUOTA_EXCEEDED',
          error_code: 'ERR_QUOTA_AI_CONVERSATIONS_EXCEEDED',
          error_detail: { message: 'quota detail' },
        }),
      })
      vi.stubGlobal('fetch', mockFetch)

      const onError = vi.fn()
      await runStream(
        { project_id: 'test-project', message: 'test' },
        { onError }
      )

      expect(onError).toHaveBeenCalledWith(
        'Translated: ERR_QUOTA_AI_CONVERSATIONS_EXCEEDED',
        'ERR_QUOTA_AI_CONVERSATIONS_EXCEEDED',
        false
      )
    })

    it('marks a busy chat session (409 ERR_SESSION_BUSY) as retryable', async () => {
      const mockFetch = vi.fn().mockResolvedValue({
        ok: false,
        status: 409,
        json: async () => ({
          detail: 'This chat session already has an active generation.',
          error_code: 'ERR_SESSION_BUSY',
        }),
      })
      vi.stubGlobal('fetch', mockFetch)

      const onError = vi.fn()
      await runStream(
        { project_id: 'test-project', message: 'test' },
        { onError }
      )

      expect(onError).toHaveBeenCalledWith(
        'Translated: ERR_SESSION_BUSY',
        'ERR_SESSION_BUSY',
        true
      )
    })

    it('reports an account task refusal once for a manual retry and never re-sends by itself', async () => {
      const status = 409
      const code = 'ERR_ACCOUNT_RUNS_BUSY'
      const mockFetch = vi.fn().mockResolvedValue({
        ok: false,
        status,
        json: async () => ({ detail: code, error_code: code }),
      })
      vi.stubGlobal('fetch', mockFetch)

      const onError = vi.fn()
      await runStream({ project_id: 'test-project', message: 'test' }, { onError })

      expect(onError).toHaveBeenCalledTimes(1)
      expect(onError).toHaveBeenCalledWith(`Translated: ${code}`, code, true)
      expect(mockFetch).toHaveBeenCalledTimes(1)
    })

    it('ignores SSE heartbeat comment frames between events', async () => {
      const onContent = vi.fn()
      const onError = vi.fn()
      const onDone = vi.fn()
      const mockStream = createMockStream([
        ': ping\n\n',
        'event: content\ndata: {"text":"第一段"}\n\n: ping\n\n',
        ': ping\n\nevent: done\ndata: {}\n\n',
      ])
      vi.stubGlobal('fetch', vi.fn().mockResolvedValue({ ok: true, status: 200, body: mockStream }))

      await runStream(
        { project_id: 'test-project', message: 'test' },
        { onContent, onError, onDone }
      )

      expect(onContent).toHaveBeenCalledTimes(1)
      expect(onContent.mock.calls[0][0]).toBe('第一段')
      expect(onDone).toHaveBeenCalledTimes(1)
      expect(onError).not.toHaveBeenCalled()
    })

    it('shows the translated error code instead of the raw backend message', async () => {
      const onError = vi.fn()
      const mockStream = createMockStream([
        'event: error\ndata: {"message":"生成回复时发生错误，请重试","code":"ERR_AGENT_UPSTREAM_UNAVAILABLE","retryable":true,"refundable":true}\n\n',
      ])
      vi.stubGlobal('fetch', vi.fn().mockResolvedValue({ ok: true, status: 200, body: mockStream }))

      await runStream({ project_id: 'test-project', message: 'test' }, { onError })

      expect(onError).toHaveBeenCalledWith(
        'Translated: ERR_AGENT_UPSTREAM_UNAVAILABLE',
        'ERR_AGENT_UPSTREAM_UNAVAILABLE',
        true
      )
    })

    it('calls onThinking for thinking events', async () => {
      const onThinking = vi.fn()
      const mockStream = createMockStream([
        'event: thinking\ndata: {"message":"Analyzing...","step":"1"}\n\n',
      ])

      const mockFetch = vi.fn().mockResolvedValue({
        ok: true,
        status: 200,
        body: mockStream,
      })
      vi.stubGlobal('fetch', mockFetch)

      await runStream(
        { project_id: 'test-project', message: 'test' },
        { onThinking }
      )

      expect(onThinking).toHaveBeenCalledWith('Analyzing...', '1')
    })

    it('calls onDone when stream completes', async () => {
      const onDone = vi.fn()
      const mockStream = createMockStream([
        'event: done\ndata: {"assistant_message_id":"assistant-1","session_id":"session-9","file_mutated":true}\n\n',
      ])

      const mockFetch = vi.fn().mockResolvedValue({
        ok: true,
        status: 200,
        body: mockStream,
      })
      vi.stubGlobal('fetch', mockFetch)

      await runStream(
        { project_id: 'test-project', message: 'test' },
        { onDone }
      )

      expect(onDone).toHaveBeenCalledWith({
        assistant_message_id: 'assistant-1',
        session_id: 'session-9',
        file_mutated: true,
      })
    })

    it('calls onWorkflowStopped callback', async () => {
      const onWorkflowStopped = vi.fn()
      const mockStream = createMockStream([
        'event: workflow_stopped\ndata: {"reason":"clarification_needed","agent_type":"writer","message":"等待您的回复"}\n\n',
      ])

      const mockFetch = vi.fn().mockResolvedValue({
        ok: true,
        status: 200,
        body: mockStream,
      })
      vi.stubGlobal('fetch', mockFetch)

      await runStream(
        { project_id: 'test-project', message: 'test' },
        { onWorkflowStopped }
      )

      expect(onWorkflowStopped).toHaveBeenCalledWith({
        reason: 'clarification_needed',
        agent_type: 'writer',
        message: '等待您的回复',
      })
    })

    it('calls onFileCreated for file creation events', async () => {
      const onFileCreated = vi.fn()
      const mockStream = createMockStream([
        'event: file_created\ndata: {"file_id":"123","file_type":"draft","title":"Chapter 1"}\n\n',
      ])

      const mockFetch = vi.fn().mockResolvedValue({
        ok: true,
        status: 200,
        body: mockStream,
      })
      vi.stubGlobal('fetch', mockFetch)

      await runStream(
        { project_id: 'test-project', message: 'test' },
        { onFileCreated }
      )

      expect(onFileCreated).toHaveBeenCalledWith('123', 'draft', 'Chapter 1')
    })

    it.each([
      {
        name: 'content_end',
        event: 'event: content_end\ndata: {}\n\n',
        callback: 'onContentEnd',
        expected: [],
      },
      {
        name: 'file_content',
        event: 'event: file_content\ndata: {"file_id":"file-1","chunk":"正文"}\n\n',
        callback: 'onFileContent',
        expected: ['file-1', '正文'],
      },
      {
        name: 'file_content_end',
        event: 'event: file_content_end\ndata: {"file_id":"file-1"}\n\n',
        callback: 'onFileContentEnd',
        expected: ['file-1'],
      },
      {
        name: 'file_edit_applied',
        event: 'event: file_edit_applied\ndata: {"edit_index":2,"op":"replace"}\n\n',
        callback: 'onFileEditApplied',
        expected: [2, 'replace'],
      },
      {
        name: 'skill_matched',
        event: 'event: skill_matched\ndata: {"skill_id":"skill-1","skill_name":"节奏","matched_trigger":"加快节奏"}\n\n',
        callback: 'onSkillMatched',
        expected: ['skill-1', '节奏', '加快节奏'],
      },
      {
        name: 'steering_received',
        event: 'event: steering_received\ndata: {"message_id":"message-1","preview":"改成夜晚"}\n\n',
        callback: 'onSteeringReceived',
        expected: ['message-1', '改成夜晚'],
      },
    ])('dispatches the live $name SSE callback', async ({ event, callback, expected }) => {
      const handler = vi.fn()
      const mockStream = createMockStream([event, 'event: done\ndata: {}\n\n'])
      vi.stubGlobal('fetch', vi.fn().mockResolvedValue({
        ok: true,
        status: 200,
        body: mockStream,
      }))

      await runStream(
        { project_id: 'test-project', message: 'test' },
        { [callback]: handler } as Parameters<typeof streamAgentRequest>[1]
      )

      await vi.waitFor(() => expect(handler).toHaveBeenCalledWith(...expected))
    })

    it('calls onContext for context events', async () => {
      const onContext = vi.fn()
      const mockStream = createMockStream([
        'event: context\ndata: {"items":[{"id":"1","type":"draft","title":"Chapter 1","content":"...","relevance_score":0.9}],"token_count":1500}\n\n',
      ])

      const mockFetch = vi.fn().mockResolvedValue({
        ok: true,
        status: 200,
        body: mockStream,
      })
      vi.stubGlobal('fetch', mockFetch)

      await runStream(
        { project_id: 'test-project', message: 'test' },
        { onContext }
      )

      expect(onContext).toHaveBeenCalledWith(
        [{ id: '1', type: 'draft', title: 'Chapter 1', content: '...', relevance_score: 0.9 }],
        1500
      )
    })

    it('handles error event from server', async () => {
      const onError = vi.fn()
      const mockStream = createMockStream([
        'event: error\ndata: {"message":"Rate limit exceeded","code":"RATE_LIMIT","retryable":true}\n\n',
      ])

      const mockFetch = vi.fn().mockResolvedValue({
        ok: true,
        status: 200,
        body: mockStream,
      })
      vi.stubGlobal('fetch', mockFetch)

      await runStream(
        { project_id: 'test-project', message: 'test' },
        { onError }
      )

      expect(onError).toHaveBeenCalledWith(
        'Rate limit exceeded',
        'RATE_LIMIT',
        true
      )
    })

    it('prefers ERR_ error code over raw server message for error events', async () => {
      const onError = vi.fn()
      const mockStream = createMockStream([
        'event: error\ndata: {"message":"quota exceeded","code":"ERR_QUOTA_AI_CONVERSATIONS_EXCEEDED","retryable":false}\n\n',
      ])

      const mockFetch = vi.fn().mockResolvedValue({
        ok: true,
        status: 200,
        body: mockStream,
      })
      vi.stubGlobal('fetch', mockFetch)

      await runStream(
        { project_id: 'test-project', message: 'test' },
        { onError }
      )

      expect(onError).toHaveBeenCalledWith(
        'Translated: ERR_QUOTA_AI_CONVERSATIONS_EXCEEDED',
        'ERR_QUOTA_AI_CONVERSATIONS_EXCEEDED',
        false
      )
    })

    it('handles multiple events in single chunk', async () => {
      const onContent = vi.fn()
      const mockStream = createMockStream([
        'event: content\ndata: {"text":"Hello "}\n\nevent: content\ndata: {"text":"World"}\n\n',
      ])

      const mockFetch = vi.fn().mockResolvedValue({
        ok: true,
        status: 200,
        body: mockStream,
      })
      vi.stubGlobal('fetch', mockFetch)

      await runStream(
        { project_id: 'test-project', message: 'test' },
        { onContent }
      )

      expect(onContent).toHaveBeenCalledTimes(2)
    })

    it('updates debug context session id when session_started event arrives', async () => {
      const mockStream = createMockStream([
        'event: session_started\ndata: {"session_id":"session-from-server"}\n\n',
        'event: done\ndata: {}\n\n',
      ])
      const mockFetch = vi.fn().mockResolvedValue({
        ok: true,
        status: 200,
        body: mockStream,
        headers: {
          get: (name: string) => {
            if (name === 'X-Trace-ID') return 'trace-1'
            if (name === 'X-Request-ID') return 'req-1'
            if (name === 'X-Agent-Run-ID') return 'run-1'
            return null
          },
        },
      })
      vi.stubGlobal('fetch', mockFetch)

      await runStream(
        { project_id: 'test-project', message: 'test' },
        {}
      )

      expect(debugContext.get()?.agent_session_id).toBe('session-from-server')
    })

    it('parses trailing done event even without final blank line delimiter', async () => {
      const onDone = vi.fn()
      const onError = vi.fn()
      const mockStream = createMockStream([
        'event: done\ndata: {"session_id":"s-1"}\n',
      ])

      const mockFetch = vi.fn().mockResolvedValue({
        ok: true,
        status: 200,
        body: mockStream,
      })
      vi.stubGlobal('fetch', mockFetch)

      await runStream(
        { project_id: 'test-project', message: 'test' },
        { onDone, onError }
      )

      expect(onDone).toHaveBeenCalledWith({ session_id: 's-1' })
      expect(onError).not.toHaveBeenCalledWith(
        expect.stringContaining('Connection interrupted'),
        'STREAM_CLOSED',
        true
      )
    })
  })

  describe('silence watchdog (the server promised keepalive pings)', () => {
    const encoder = new TextEncoder()

    function openStream(headers: Record<string, string>) {
      let streamController!: ReadableStreamDefaultController<Uint8Array>
      const body = new ReadableStream<Uint8Array>({
        start(controller) { streamController = controller },
      })
      vi.stubGlobal('fetch', vi.fn().mockResolvedValue({
        ok: true,
        status: 200,
        body,
        headers: { get: (name: string) => headers[name] ?? null },
      }))
      const onError = vi.fn()
      const onClosed = vi.fn()
      const onContent = vi.fn()
      const controller = streamAgentRequest(
        { project_id: 'test-project', message: 'test' },
        { onError, onClosed, onContent },
      )
      return {
        controller,
        onError,
        onClosed,
        onContent,
        send: (frame: string) => streamController.enqueue(encoder.encode(frame)),
      }
    }
    const DETACHED = { 'X-Agent-Run-ID': 'run-1', 'X-Agent-Detach': '1' }

    beforeEach(() => {
      vi.useFakeTimers()
    })

    afterEach(() => {
      vi.useRealTimers()
    })

    it('ends the request as a retryable transport drop after 45 s without a single byte', async () => {
      const stream = openStream(DETACHED)
      await vi.advanceTimersByTimeAsync(0)
      stream.send('event: content\ndata: {"text":"first words"}\n\n')

      await vi.advanceTimersByTimeAsync(STREAM_SILENCE_TIMEOUT_MS - 1000)
      expect(stream.onError).not.toHaveBeenCalled()
      expect(stream.controller.signal.aborted).toBe(false)

      await vi.advanceTimersByTimeAsync(1000)
      expect(stream.onContent).toHaveBeenCalledWith('first words', undefined)
      expect(stream.onError).toHaveBeenCalledTimes(1)
      expect(stream.onError).toHaveBeenCalledWith(expect.any(String), 'STREAM_ERROR', true)
      // The dead connection is dropped, and the request reports itself closed exactly once.
      expect(stream.controller.signal.aborted).toBe(true)
      expect(stream.onClosed).toHaveBeenCalledTimes(1)
      // One generation request: the watchdog never re-sends it.
      expect(vi.mocked(fetch)).toHaveBeenCalledTimes(1)
    })

    it('stays quiet as long as pings keep arriving', async () => {
      const stream = openStream(DETACHED)
      await vi.advanceTimersByTimeAsync(0)

      for (let elapsed = 0; elapsed < 5 * 60_000; elapsed += 15_000) {
        await vi.advanceTimersByTimeAsync(15_000)
        stream.send(': ping\n\n')
      }
      await vi.advanceTimersByTimeAsync(STREAM_SILENCE_TIMEOUT_MS - 1000)

      expect(stream.onError).not.toHaveBeenCalled()
      expect(stream.controller.signal.aborted).toBe(false)
    })

    it('never drops a silent connection when the server did not announce detach', async () => {
      // An older server cancels a round whose connection drops: aborting would end a paid round.
      const stream = openStream({ 'X-Agent-Run-ID': 'run-1' })
      await vi.advanceTimersByTimeAsync(0)

      await vi.advanceTimersByTimeAsync(10 * 60_000)

      expect(stream.onError).not.toHaveBeenCalled()
      expect(stream.controller.signal.aborted).toBe(false)
      expect(stream.onClosed).not.toHaveBeenCalled()
    })

    it('restarts the window when its timer fires late (the page was frozen)', async () => {
      const stream = openStream(DETACHED)
      await vi.advanceTimersByTimeAsync(0)
      await vi.advanceTimersByTimeAsync(30_000)

      // Timers were suspended for ten minutes; the wall clock moved on without them.
      vi.setSystemTime(Date.now() + 10 * 60_000)
      await vi.advanceTimersByTimeAsync(15_000)
      expect(stream.onError).not.toHaveBeenCalled()

      // Back in the foreground the connection gets a full window to prove it is alive.
      await vi.advanceTimersByTimeAsync(STREAM_SILENCE_TIMEOUT_MS - 1000)
      expect(stream.onError).not.toHaveBeenCalled()
      await vi.advanceTimersByTimeAsync(1000)
      expect(stream.onError).toHaveBeenCalledWith(expect.any(String), 'STREAM_ERROR', true)
    })

    it('restarts the window when the page becomes visible again', async () => {
      const stream = openStream(DETACHED)
      await vi.advanceTimersByTimeAsync(0)
      await vi.advanceTimersByTimeAsync(40_000)

      document.dispatchEvent(new Event('visibilitychange'))
      await vi.advanceTimersByTimeAsync(STREAM_SILENCE_TIMEOUT_MS - 1000)
      expect(stream.onError).not.toHaveBeenCalled()

      await vi.advanceTimersByTimeAsync(1000)
      expect(stream.onError).toHaveBeenCalledTimes(1)
    })

    it('does not turn a finished round into a failure when the server never closes the stream', async () => {
      const stream = openStream(DETACHED)
      await vi.advanceTimersByTimeAsync(0)
      // The terminal frame arrives, then nothing, not even a close.
      stream.send('event: done\ndata: {}\n\n')

      await vi.advanceTimersByTimeAsync(STREAM_SILENCE_TIMEOUT_MS + 1000)

      // The round's outcome stands; the idle connection is just closed.
      expect(stream.onError).not.toHaveBeenCalled()
      expect(stream.controller.signal.aborted).toBe(true)
      expect(stream.onClosed).toHaveBeenCalledTimes(1)
    })
  })

  describe('stopAgentRun', () => {
    it('sends the run id and / or the run token, and the files the editor could not save', async () => {
      vi.mocked(api.post).mockResolvedValue({ stop_requested: true })

      await stopAgentRun({ agentRunId: 'run-42' })
      await stopAgentRun({ clientRunToken: 'token-42' })
      await stopAgentRun({ agentRunId: 'run-42', clientRunToken: 'token-42', keepFileIds: ['ch-typed'] })

      const bodies = vi.mocked(api.post).mock.calls.map(([endpoint, body]) => [endpoint, body])
      expect(bodies).toEqual([
        ['/api/v1/agent/stop', { agent_run_id: 'run-42' }],
        ['/api/v1/agent/stop', { client_run_token: 'token-42' }],
        ['/api/v1/agent/stop', {
          agent_run_id: 'run-42',
          client_run_token: 'token-42',
          keep_file_ids: ['ch-typed'],
        }],
      ])
    })

    it('asks for keepalive only when the page is going away', async () => {
      vi.mocked(api.post).mockResolvedValue({ stop_requested: true })

      await stopAgentRun({ agentRunId: 'run-42' })
      await stopAgentRun({ agentRunId: 'run-42', keepalive: true })

      expect(vi.mocked(api.post).mock.calls[0][2]).not.toHaveProperty('keepalive')
      expect(vi.mocked(api.post).mock.calls[1][2]).toMatchObject({ keepalive: true })
    })

    it('tells a recorded stop from a run that is not there and from a request that never arrived', async () => {
      vi.mocked(api.post).mockResolvedValueOnce({ stop_requested: true })
      await expect(stopAgentRun({ agentRunId: 'run-42' })).resolves.toBe('recorded')

      // The server answered: nothing to stop (already over, or not registered yet).
      vi.mocked(api.post).mockResolvedValueOnce({ stop_requested: false })
      await expect(stopAgentRun({ agentRunId: 'run-42' })).resolves.toBe('not_running')
      // An older server rejects a stop without agent_run_id.
      vi.mocked(api.post).mockRejectedValueOnce(new ApiError(422, 'Unprocessable'))
      await expect(stopAgentRun({ clientRunToken: 'token-42' })).resolves.toBe('not_running')
      vi.mocked(api.post).mockRejectedValueOnce(new ApiError(404, 'Not found'))
      await expect(stopAgentRun({ agentRunId: 'run-42' })).resolves.toBe('not_running')

      // The stop did not reach the server: the run may still be going.
      vi.mocked(api.post).mockRejectedValueOnce(new TypeError('Failed to fetch'))
      await expect(stopAgentRun({ agentRunId: 'run-42' })).resolves.toBe('failed')
      vi.mocked(api.post).mockRejectedValueOnce(new ApiError(503, 'Unavailable'))
      await expect(stopAgentRun({ agentRunId: 'run-42' })).resolves.toBe('failed')
      vi.mocked(api.post).mockRejectedValueOnce(new ApiError(429, 'Slow down'))
      await expect(stopAgentRun({ agentRunId: 'run-42' })).resolves.toBe('failed')
    })

    it('sends nothing when it has no way to name the run', async () => {
      await expect(stopAgentRun({})).resolves.toBe('not_running')
      expect(api.post).not.toHaveBeenCalled()
    })
  })

  describe('stopAgentRunReliably', () => {
    beforeEach(() => {
      vi.useFakeTimers()
    })

    afterEach(() => {
      vi.useRealTimers()
    })

    it('keeps re-sending a stop that did not arrive, and stops as soon as the server answers', async () => {
      vi.mocked(api.post)
        .mockRejectedValueOnce(new TypeError('Failed to fetch'))
        .mockRejectedValueOnce(new ApiError(502, 'Bad gateway'))
        .mockRejectedValueOnce(new TypeError('Failed to fetch'))
        .mockResolvedValueOnce({ stop_requested: true })

      const first = stopAgentRunReliably({ agentRunId: 'run-retry', clientRunToken: 'token-retry' })

      // The caller hears about the first attempt; the rest happens in the background.
      await expect(first).resolves.toBe('failed')
      expect(api.post).toHaveBeenCalledTimes(1)
      await vi.advanceTimersByTimeAsync(1000)
      expect(api.post).toHaveBeenCalledTimes(2)
      await vi.advanceTimersByTimeAsync(2000)
      expect(api.post).toHaveBeenCalledTimes(3)
      await vi.advanceTimersByTimeAsync(3999)
      expect(api.post).toHaveBeenCalledTimes(3)
      await vi.advanceTimersByTimeAsync(1)
      expect(api.post).toHaveBeenCalledTimes(4)

      // Recorded: nothing more is sent, however long we wait.
      await vi.advanceTimersByTimeAsync(10 * 60_000)
      expect(api.post).toHaveBeenCalledTimes(4)
      for (const [endpoint, body] of vi.mocked(api.post).mock.calls) {
        expect(endpoint).toBe('/api/v1/agent/stop')
        expect(body).toEqual({ agent_run_id: 'run-retry', client_run_token: 'token-retry' })
      }
    })

    it('does not retry when the server says the run is not there', async () => {
      vi.mocked(api.post).mockResolvedValue({ stop_requested: false })

      await expect(stopAgentRunReliably({ agentRunId: 'run-gone' })).resolves.toBe('not_running')
      await vi.advanceTimersByTimeAsync(60_000)

      expect(api.post).toHaveBeenCalledTimes(1)
    })

    it('gives up after about ten minutes of failures', async () => {
      vi.mocked(api.post).mockRejectedValue(new TypeError('Failed to fetch'))

      await expect(stopAgentRunReliably({ agentRunId: 'run-offline' })).resolves.toBe('failed')
      await vi.advanceTimersByTimeAsync(10 * 60_000)
      const attempts = vi.mocked(api.post).mock.calls.length
      // 1 + backoff (1, 2, 4, 8 s) + one every 15 s for the rest of the ten minutes.
      expect(attempts).toBeGreaterThan(40)
      expect(attempts).toBeLessThan(46)

      await vi.advanceTimersByTimeAsync(10 * 60_000)
      expect(api.post).toHaveBeenCalledTimes(attempts)
    })

    it('merges concurrent stops for the same run into one request stream', async () => {
      let answer!: (value: { stop_requested: boolean }) => void
      vi.mocked(api.post).mockImplementationOnce(() => new Promise((resolve) => { answer = resolve }))

      // Headers had not arrived for the first call; the second knows the run id and a file to keep.
      const byToken = stopAgentRunReliably({ clientRunToken: 'token-merge' })
      const byIdAndToken = stopAgentRunReliably({
        agentRunId: 'run-merge',
        clientRunToken: 'token-merge',
        keepFileIds: ['ch-typed'],
        keepalive: true,
      })
      expect(api.post).toHaveBeenCalledTimes(1)
      answer({ stop_requested: false })
      await expect(byToken).resolves.toBe('not_running')
      await expect(byIdAndToken).resolves.toBe('not_running')

      // A different run is not swallowed by the merge, and a finished stop can be asked again.
      vi.mocked(api.post).mockResolvedValue({ stop_requested: true })
      await expect(stopAgentRunReliably({ clientRunToken: 'token-other' })).resolves.toBe('recorded')
      await expect(stopAgentRunReliably({ clientRunToken: 'token-merge' })).resolves.toBe('recorded')
      expect(api.post).toHaveBeenCalledTimes(3)
    })

    it('carries what a later call knows into the next re-send', async () => {
      vi.mocked(api.post)
        .mockRejectedValueOnce(new TypeError('Failed to fetch'))
        .mockResolvedValueOnce({ stop_requested: true })

      await expect(stopAgentRunReliably({ clientRunToken: 'token-late' })).resolves.toBe('failed')
      await expect(
        stopAgentRunReliably({ agentRunId: 'run-late', clientRunToken: 'token-late', keepFileIds: ['ch-typed'] }),
      ).resolves.toBe('failed')
      await vi.advanceTimersByTimeAsync(1000)

      expect(api.post).toHaveBeenCalledTimes(2)
      expect(vi.mocked(api.post).mock.calls[1][1]).toEqual({
        agent_run_id: 'run-late',
        client_run_token: 'token-late',
        keep_file_ids: ['ch-typed'],
      })
    })
  })

  describe('fetchAgentRunStatus', () => {
    const run = {
      agent_run_id: 'run-1',
      project_id: 'proj-1',
      session_id: 'sess-1',
      client_run_token: 'token-1',
      detached: true,
      stop_requested: false,
      elapsed_ms: 1234,
    }
    const respond = (status: number, body?: unknown) =>
      vi.stubGlobal('fetch', vi.fn().mockResolvedValue({
        ok: status >= 200 && status < 300,
        status,
        json: async () => body,
      }))

    it('asks about one run by id and token, or about the account when given neither', async () => {
      respond(200, { state: 'idle', run: null })

      await fetchAgentRunStatus({ agentRunId: 'run-1', clientRunToken: 'token-1' })
      await fetchAgentRunStatus()

      const [first, second] = vi.mocked(fetch).mock.calls
      expect(String(first[0])).toMatch(/\/api\/v1\/agent\/runs\/status\?agent_run_id=run-1&client_run_token=token-1$/)
      expect(first[1]).toMatchObject({ method: 'GET' })
      expect(String(second[0])).toMatch(/\/api\/v1\/agent\/runs\/status$/)
    })

    it('passes running, busy and idle through', async () => {
      respond(200, { state: 'running', run })
      await expect(fetchAgentRunStatus({ agentRunId: 'run-1' })).resolves.toEqual({ state: 'running', run })

      respond(200, { state: 'busy', run: null })
      await expect(fetchAgentRunStatus({ agentRunId: 'run-1' })).resolves.toEqual({ state: 'busy', run: null })

      respond(200, { state: 'idle', run: null })
      await expect(fetchAgentRunStatus({ agentRunId: 'run-1' })).resolves.toEqual({ state: 'idle', run: null })
    })

    it('treats a server without the endpoint (404) as nothing running', async () => {
      respond(404, { detail: 'Not Found' })
      await expect(fetchAgentRunStatus({ agentRunId: 'run-1' })).resolves.toEqual({ state: 'idle', run: null })
    })

    it.each([500, 502, 503, 429])('cannot tell on HTTP %i', async (status) => {
      respond(status, { error_code: 'ERR_INTERNAL_SERVER_ERROR' })
      await expect(fetchAgentRunStatus({ agentRunId: 'run-1' })).resolves.toBeNull()
    })

    it('cannot tell on a network error or an answer it does not understand', async () => {
      vi.stubGlobal('fetch', vi.fn().mockRejectedValue(new TypeError('Failed to fetch')))
      await expect(fetchAgentRunStatus({ agentRunId: 'run-1' })).resolves.toBeNull()

      respond(200, { state: 'paused' })
      await expect(fetchAgentRunStatus({ agentRunId: 'run-1' })).resolves.toBeNull()
      respond(200, {})
      await expect(fetchAgentRunStatus({ agentRunId: 'run-1' })).resolves.toBeNull()
    })
  })

  describe('fetchSuggestions', () => {
    it('returns suggestions array on success', async () => {
      const mockFetch = vi.fn().mockResolvedValue({
        ok: true,
        json: async () => ({
          suggestions: ['Write chapter 1', 'Add character', 'Continue story'],
        }),
      })
      vi.stubGlobal('fetch', mockFetch)

      const result = await fetchSuggestions('test-project')

      expect(result).toEqual(['Write chapter 1', 'Add character', 'Continue story'])
      expect(mockFetch).toHaveBeenCalledWith(
        expect.stringContaining('/agent/suggest'),
        expect.objectContaining({
          method: 'POST',
          body: expect.stringContaining('"count":3'),
        })
      )
    })

    it('preserves an explicitly empty successful result', async () => {
      vi.stubGlobal('fetch', vi.fn().mockResolvedValue({
        ok: true, json: async () => ({ suggestions: [] }),
      }))
      expect(await fetchSuggestions('test-project')).toEqual([])
    })

    it('returns null on failure', async () => {
      const mockFetch = vi.fn().mockResolvedValue({
        ok: false,
        status: 500,
      })
      vi.stubGlobal('fetch', mockFetch)

      const result = await fetchSuggestions('test-project')

      expect(result).toBeNull()
    })

    it('stays silent when the suggestion rate limit or daily cap is hit (429)', async () => {
      const { logger } = await import('../logger')
      const errorSpy = vi.spyOn(logger, 'error')
      const mockFetch = vi.fn().mockResolvedValue({
        ok: false,
        status: 429,
        json: async () => ({ detail: 'Rate limit exceeded. Please try again later.' }),
      })
      vi.stubGlobal('fetch', mockFetch)

      const result = await fetchSuggestions('test-project')

      expect(result).toBeNull()
      expect(errorSpy).not.toHaveBeenCalled()
      errorSpy.mockRestore()
    })

    it('stops asking for suggestions until Retry-After once the cap is hit', async () => {
      const now = vi.spyOn(Date, 'now').mockReturnValue(1_000_000)
      const mockFetch = vi.fn().mockResolvedValue({
        ok: false,
        status: 429,
        headers: new Headers({ 'Retry-After': '3600' }),
      })
      vi.stubGlobal('fetch', mockFetch)

      expect(await fetchSuggestions('test-project')).toBeNull()
      expect(await fetchSuggestions('test-project')).toBeNull()
      expect(mockFetch).toHaveBeenCalledTimes(1)

      // 换了登录会话（另一个账号）不受上一个会话的限流影响
      localStorage.setItem('refresh_token', 'another-session-refresh-token')
      expect(await fetchSuggestions('test-project')).toBeNull()
      expect(mockFetch).toHaveBeenCalledTimes(2)

      // 过了 Retry-After 照常请求
      now.mockReturnValue(1_000_000 + 3600 * 1000 + 1)
      mockFetch.mockResolvedValue({ ok: true, json: async () => ({ suggestions: ['继续写'] }) })
      expect(await fetchSuggestions('test-project')).toEqual(['继续写'])
      expect(mockFetch).toHaveBeenCalledTimes(3)
    })

    it('limits count to max 5', async () => {
      const mockFetch = vi.fn().mockResolvedValue({
        ok: true,
        json: async () => ({ suggestions: [] }),
      })
      vi.stubGlobal('fetch', mockFetch)

      await fetchSuggestions('test-project', undefined, 10)

      const callArgs = mockFetch.mock.calls[0]
      const body = JSON.parse(callArgs[1].body)
      expect(body.count).toBe(5)
    })

    it('slices recent messages to last 5', async () => {
      const mockFetch = vi.fn().mockResolvedValue({
        ok: true,
        json: async () => ({ suggestions: [] }),
      })
      vi.stubGlobal('fetch', mockFetch)

      const messages = [
        { role: 'user', content: 'msg1' },
        { role: 'assistant', content: 'msg2' },
        { role: 'user', content: 'msg3' },
        { role: 'assistant', content: 'msg4' },
        { role: 'user', content: 'msg5' },
        { role: 'assistant', content: 'msg6' },
        { role: 'user', content: 'msg7' },
      ]

      await fetchSuggestions('test-project', messages)

      const callArgs = mockFetch.mock.calls[0]
      const body = JSON.parse(callArgs[1].body)
      expect(body.recent_messages).toHaveLength(5)
      expect(body.recent_messages[0].content).toBe('msg3')
    })

    it('handles 401 with token refresh', async () => {
      localStorage.setItem('refresh_token', 'suggest-refresh-token')
      const mockFetch = vi.fn().mockImplementation((input: RequestInfo | URL) => {
        if (String(input).includes('/api/auth/refresh')) {
          return Promise.resolve({
            ok: true,
            status: 200,
            json: async () => ({
              access_token: 'rotated-suggest-token',
              refresh_token: 'rotated-suggest-refresh',
              user: { id: 'user-1' },
            }),
          })
        }
        if (mockFetch.mock.calls.length === 1) {
          return Promise.resolve({ ok: false, status: 401 })
        }
        return Promise.resolve({
          ok: true,
          json: async () => ({ suggestions: ['test'] }),
        })
      })
      vi.stubGlobal('fetch', mockFetch)

      const result = await fetchSuggestions('test-project')

      expect(mockFetch).toHaveBeenCalledTimes(3)
      expect(String(mockFetch.mock.calls[1]?.[0])).toContain('/api/auth/refresh')
      expect(result).toEqual(['test'])
    })

    it('returns null on network error', async () => {
      const mockFetch = vi.fn().mockRejectedValue(new Error('Network error'))
      vi.stubGlobal('fetch', mockFetch)

      const result = await fetchSuggestions('test-project')

      expect(result).toBeNull()
    })

    it('handles missing suggestions field', async () => {
      const mockFetch = vi.fn().mockResolvedValue({
        ok: true,
        json: async () => ({ data: 'something else' }),
      })
      vi.stubGlobal('fetch', mockFetch)

      const result = await fetchSuggestions('test-project')

      expect(result).toBeNull()
    })
  })

  describe('sendSteeringRequest', () => {
    it('delegates to api.post with session_id and message', async () => {
      vi.mocked(api.post).mockResolvedValue({ message_id: 'steer-1', queued: true })

      const result = await sendSteeringRequest('session-1', 'focus chapter 2')

      expect(result).toEqual({ message_id: 'steer-1', queued: true })
      expect(api.post).toHaveBeenCalledWith('/api/v1/agent/steer', {
        session_id: 'session-1',
        message: 'focus chapter 2',
      })
    })

    it('propagates errors from api.post', async () => {
      vi.mocked(api.post).mockRejectedValue(new Error('Not Found'))

      await expect(sendSteeringRequest('session-2', 'revise ending')).rejects.toThrow('Not Found')
    })
  })
})
