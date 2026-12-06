import { act, render, screen } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import * as subscriptionApi from '../../lib/subscriptionApi'
import { msUntilNextBeijingMidnightReset } from '../../lib/dateUtils'
import { QuotaBadge } from '../subscription/QuotaBadge'

vi.mock('../../lib/subscriptionApi', () => ({
  subscriptionApi: {
    getQuota: vi.fn(),
    getStatus: vi.fn(async () => ({ tier: "free" })),
  },
  subscriptionQueryKeys: {
    status: () => ['subscription-status', 'test-user'],
    quota: () => ['subscription-quota', 'test-user'],
    quotaLite: () => ['quota', 'test-user'],
  },
}))

vi.mock('react-i18next', () => ({
  useTranslation: () => ({
    t: (key: string, defaultValue: string, values?: { used?: number; limit?: number }) => {
      if (key === 'subscription.aiUsageUnlimited') {
        return 'AI 消息不限条数'
      }
      if (key === 'subscription.aiUsageCount') {
        return `今日 AI 消息 ${values?.used}/${values?.limit} 条`
      }
      return defaultValue
    },
  }),
}))

const mockGetQuota = vi.mocked(subscriptionApi.subscriptionApi.getQuota)

function renderWithQuery(ui: JSX.Element) {
  const queryClient = new QueryClient({
    defaultOptions: {
      queries: {
        retry: false,
      },
    },
  })

  return render(<QueryClientProvider client={queryClient}>{ui}</QueryClientProvider>)
}

describe('QuotaBadge', () => {
  beforeEach(() => {
    vi.clearAllMocks()
  })

  it('renders normal quota usage with neutral variant', async () => {
    mockGetQuota.mockResolvedValue({
      ai_conversations: {
        used: 4,
        limit: 10,
        reset_at: '2026-03-08T00:00:00Z',
      },
      projects: {
        used: 1,
        limit: 3,
      },
    })

    renderWithQuery(<QuotaBadge />)

    const usage = await screen.findByText('今日 AI 消息 4/10 条')
    expect(usage).toBeInTheDocument()
    expect(usage.parentElement?.className).toContain('bg-[hsl(var(--bg-tertiary))]')
  })

  it('renders warning variant when usage reaches 80%', async () => {
    mockGetQuota.mockResolvedValue({
      ai_conversations: {
        used: 8,
        limit: 10,
        reset_at: '2026-03-08T00:00:00Z',
      },
      projects: {
        used: 1,
        limit: 3,
      },
    })

    renderWithQuery(<QuotaBadge />)

    const usage = await screen.findByText('今日 AI 消息 8/10 条')
    expect(usage.parentElement?.className).toContain('bg-[hsl(var(--warning)/0.15)]')
  })

  it('renders info variant when usage reaches 50%', async () => {
    mockGetQuota.mockResolvedValue({
      ai_conversations: {
        used: 5,
        limit: 10,
        reset_at: '2026-03-08T00:00:00Z',
      },
      projects: {
        used: 1,
        limit: 3,
      },
    })

    renderWithQuery(<QuotaBadge />)

    const usage = await screen.findByText('今日 AI 消息 5/10 条')
    expect(usage.parentElement?.className).toContain('bg-[hsl(var(--info)/0.15)]')
  })

  it('renders error variant when usage is exhausted', async () => {
    mockGetQuota.mockResolvedValue({
      ai_conversations: {
        used: 10,
        limit: 10,
        reset_at: '2026-03-08T00:00:00Z',
      },
      projects: {
        used: 3,
        limit: 3,
      },
    })

    renderWithQuery(<QuotaBadge />)

    const usage = await screen.findByText('今日 AI 消息 10/10 条')
    expect(usage.parentElement?.className).toContain('bg-[hsl(var(--error)/0.15)]')
  })

  it('renders unlimited label when quota limit is -1', async () => {
    mockGetQuota.mockResolvedValue({
      ai_conversations: {
        used: 999,
        limit: -1,
        reset_at: '2026-03-08T00:00:00Z',
      },
      projects: {
        used: 10,
        limit: -1,
      },
    })

    renderWithQuery(<QuotaBadge />)

    expect(await screen.findByText('AI 消息不限条数')).toBeInTheDocument()
  })

  describe('idle polling removal, Beijing midnight reset, and visibility refetch', () => {
    afterEach(() => {
      vi.useRealTimers()
      Object.defineProperty(document, 'visibilityState', {
        configurable: true,
        value: 'visible',
      })
    })

    it('computes milliseconds until next Beijing midnight reset (00:00:05 UTC+8)', () => {
      // 2026-12-05T15:59:00Z == 2026-12-05T23:59:00+08:00 -> 65s until 00:00:05+08:00
      expect(msUntilNextBeijingMidnightReset(Date.parse('2026-12-05T15:59:00Z'))).toBe(65_000)
      // 2026-12-05T16:00:02Z == 2026-12-06T00:00:02+08:00 -> 3s until 00:00:05+08:00
      expect(msUntilNextBeijingMidnightReset(Date.parse('2026-12-05T16:00:02Z'))).toBe(3_000)
    })

    it('does not poll every 60s while idle, invalidates once at Beijing midnight, and cleans up on unmount', async () => {
      vi.useFakeTimers()
      // 23:50:00 Beijing time (10 minutes + 5 seconds before next reset)
      vi.setSystemTime(new Date('2026-12-05T15:50:00Z'))

      mockGetQuota.mockResolvedValue({
        ai_conversations: { used: 3, limit: 3, reset_at: '2026-12-05T16:00:00Z' },
        projects: { used: 1, limit: 3 },
      })

      const { unmount } = renderWithQuery(<QuotaBadge />)
      await act(async () => {
        await Promise.resolve()
      })
      expect(mockGetQuota).toHaveBeenCalledTimes(1)

      // Advance 9 minutes (9x old 60s interval) — zero idle polling requests
      await act(async () => {
        await vi.advanceTimersByTimeAsync(9 * 60 * 1000)
      })
      expect(mockGetQuota).toHaveBeenCalledTimes(1)

      // Cross Beijing midnight 00:00:05 (+65s more -> 10m 5s total) -> refetches once
      await act(async () => {
        await vi.advanceTimersByTimeAsync(65 * 1000)
      })
      expect(mockGetQuota).toHaveBeenCalledTimes(2)

      // Unmount cleans up the rescheduled next-day timer
      unmount()
      await act(async () => {
        await vi.advanceTimersByTimeAsync(24 * 60 * 60 * 1000)
      })
      expect(mockGetQuota).toHaveBeenCalledTimes(2)
    })

    it('refetches on visibilitychange only when visible and cached quota is older than 15 minutes', async () => {
      vi.useFakeTimers()
      vi.setSystemTime(new Date('2026-12-05T04:00:00Z'))

      mockGetQuota.mockResolvedValue({
        ai_conversations: { used: 1, limit: 3, reset_at: '2026-12-05T16:00:00Z' },
        projects: { used: 1, limit: 3 },
      })

      renderWithQuery(<QuotaBadge />)
      await act(async () => {
        await Promise.resolve()
      })
      expect(mockGetQuota).toHaveBeenCalledTimes(1)

      // Tab becomes visible after 5 minutes (< 15 min) -> no refetch
      vi.advanceTimersByTime(5 * 60 * 1000)
      Object.defineProperty(document, 'visibilityState', { configurable: true, value: 'visible' })
      await act(async () => {
        document.dispatchEvent(new Event('visibilitychange'))
        await Promise.resolve()
      })
      expect(mockGetQuota).toHaveBeenCalledTimes(1)

      // Tab becomes visible after 15+ minutes -> refetches once
      vi.advanceTimersByTime(15 * 60 * 1000)
      await act(async () => {
        document.dispatchEvent(new Event('visibilitychange'))
        await Promise.resolve()
      })
      expect(mockGetQuota).toHaveBeenCalledTimes(2)
    })

    it('refetches on visibilitychange across Beijing midnight even if under 15 minutes elapsed', async () => {
      vi.useFakeTimers()
      // 15:55 UTC = 23:55 Beijing time
      vi.setSystemTime(new Date('2026-12-05T15:55:00Z'))

      mockGetQuota.mockResolvedValue({
        ai_conversations: { used: 3, limit: 3, reset_at: '2026-12-05T16:00:00Z' },
        projects: { used: 1, limit: 3 },
      })

      renderWithQuery(<QuotaBadge />)
      await act(async () => {
        await Promise.resolve()
      })
      expect(mockGetQuota).toHaveBeenCalledTimes(1)

      // Simulate OS sleep jumping wall clock 10 minutes across Beijing midnight (00:05 UTC+8)
      // without firing timers during suspend.
      vi.setSystemTime(new Date('2026-12-05T16:05:00Z'))
      Object.defineProperty(document, 'visibilityState', { configurable: true, value: 'visible' })
      await act(async () => {
        document.dispatchEvent(new Event('visibilitychange'))
        await Promise.resolve()
      })
      expect(mockGetQuota).toHaveBeenCalledTimes(2)
    })
  })
})
