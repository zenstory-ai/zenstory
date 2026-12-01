import { fireEvent, render, screen } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { beforeEach, describe, expect, it, vi } from 'vitest'

import * as subscriptionApi from '../../lib/subscriptionApi'
import { QuotaBadge } from '../subscription/QuotaBadge'

const mockGetOptions = vi.hoisted(() => vi.fn(async () => ({ enabled: true, payment_methods: ['alipay'] })))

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

vi.mock('../../lib/paymentApi', () => ({
  paymentApi: {
    getOptions: mockGetOptions,
  },
  paymentQueryKeys: {
    options: () => ['payment-options', 'test-user'],
  },
}))

vi.mock('react-i18next', () => ({
  useTranslation: () => ({
    t: (key: string, defaultValue: string, values?: Record<string, string | number | null | undefined>) => {
      if (key === 'subscription.aiUsageUnlimited') return 'AI 消息不限条数'
      if (key === 'subscription.aiUsageCount') return `今日 AI 消息 ${values?.used}/${values?.limit} 条`
      return defaultValue.replace(/\{\{(\w+)\}\}/g, (_match, name: string) => String(values?.[name] ?? ''))
    },
  }),
}))

const mockGetQuota = vi.mocked(subscriptionApi.subscriptionApi.getQuota)
const mockGetStatus = vi.mocked(subscriptionApi.subscriptionApi.getStatus)

const quotaResponse = (used: number, limit: number) => ({
  ai_conversations: { used, limit, reset_at: '2026-10-09T16:00:00Z' },
  projects: { used: 1, limit: 3 },
}) as never

function renderWithQuery(ui: JSX.Element) {
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  return render(<QueryClientProvider client={queryClient}>{ui}</QueryClientProvider>)
}

describe('QuotaBadge compact', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    sessionStorage.clear()
    localStorage.clear()
    mockGetStatus.mockResolvedValue({ tier: 'free', status: 'none', display_name: '免费版', current_period_end: null, days_remaining: null, features: {} })
    mockGetOptions.mockResolvedValue({ enabled: true, payment_methods: ['alipay'] })
  })

  it('shows only used/limit and gives screen readers the full wording', async () => {
    mockGetQuota.mockResolvedValue(quotaResponse(4, 10))

    renderWithQuery(<QuotaBadge compact />)

    const pill = await screen.findByTestId('quota-badge-compact')
    // A static counter is not a live region and must not compete with real status messages.
    expect(screen.queryByRole('status')).not.toBeInTheDocument()
    expect(pill).toHaveAttribute('title', '今日 AI 消息 4/10 条')
    expect(screen.getByText('今日 AI 消息 4/10 条')).toHaveClass('sr-only')
    expect(screen.getByText('4/10').closest('[aria-hidden="true"]')).not.toBeNull()
  })

  it('makes the compact quota pill itself an accessible upgrade button without an extra icon', async () => {
    mockGetQuota.mockResolvedValue(quotaResponse(10, 10))

    renderWithQuery(<QuotaBadge compact />)

    const upgrade = await screen.findByRole('button', { name: '开通 Pro' })
    expect(upgrade).toHaveAttribute('data-testid', 'quota-badge-compact')
    expect(upgrade).toHaveAttribute('title', '今日 AI 消息 10/10 条 · 开通 Pro')
    expect(screen.getAllByRole('button')).toHaveLength(1)
  })

  it('keeps the default full label and renders a unified primary button when compact is not set', async () => {
    mockGetQuota.mockResolvedValue(quotaResponse(10, 10))

    renderWithQuery(<QuotaBadge />)

    expect(await screen.findByText('今日 AI 消息 10/10 条')).toBeInTheDocument()
    const upgradeBtn = await screen.findByRole('button', { name: '开通 Pro' })
    expect(upgradeBtn).toHaveTextContent('开通 Pro')
    expect(upgradeBtn.className).toContain('bg-[hsl(var(--primary))]')
    expect(screen.queryByTestId('quota-badge-compact')).not.toBeInTheDocument()
  })

  it('replaces the ∞ pill with an expiring Pro countdown link when <= 7 days remain', async () => {
    mockGetQuota.mockResolvedValue(quotaResponse(25, -1))
    mockGetStatus.mockResolvedValue({
      tier: 'pro',
      status: 'active',
      display_name: 'Pro',
      current_period_end: '2026-11-10T08:00:00Z',
      days_remaining: 5,
      features: {},
    })

    renderWithQuery(<QuotaBadge compact />)

    const link = await screen.findByRole('link', { name: 'Pro 剩余 5 天 · 续费 Pro' })
    expect(link).toHaveAttribute('data-testid', 'quota-badge-compact')
    expect(link).toHaveAttribute('href', '/dashboard/billing?plan=pro&source=renewal_reminder_editor')
    expect(link).toHaveTextContent('Pro 剩 5 天')

    fireEvent.click(link)
    expect(sessionStorage.getItem('payment_cycle_intent')).toBe('month')
  })

  it('shows Ends today copy when active Pro has 0 days remaining', async () => {
    mockGetQuota.mockResolvedValue(quotaResponse(25, -1))
    mockGetStatus.mockResolvedValue({
      tier: 'pro',
      status: 'active',
      display_name: 'Pro',
      current_period_end: '2026-11-05T08:00:00Z',
      days_remaining: 0,
      features: {},
    })

    renderWithQuery(<QuotaBadge compact />)

    const link = await screen.findByRole('link', { name: 'Pro 今日到期 · 续费 Pro' })
    expect(link).toHaveTextContent('今日到期')
    expect(link).toHaveAttribute('href', '/dashboard/billing?plan=pro&source=renewal_reminder_editor')
  })

  it('keeps the neutral ∞ pill when active Pro has more than 7 days remaining', async () => {
    mockGetQuota.mockResolvedValue(quotaResponse(25, -1))
    mockGetStatus.mockResolvedValue({
      tier: 'pro',
      status: 'active',
      display_name: 'Pro',
      current_period_end: '2026-11-25T08:00:00Z',
      days_remaining: 20,
      features: {},
    })

    renderWithQuery(<QuotaBadge compact />)

    const pill = await screen.findByTestId('quota-badge-compact')
    expect(pill.tagName).toBe('SPAN')
    expect(pill).toHaveTextContent('∞')
    expect(screen.queryByRole('link')).not.toBeInTheDocument()
  })

  it('shows a Pro expired renew link inside the workbench for recently expired Pro accounts', async () => {
    localStorage.setItem('zenstory-language', 'zh')
    mockGetQuota.mockResolvedValue({
      ai_conversations: { used: 0, limit: 3, reset_at: '2026-11-18T16:00:00Z', lifetime_used: 12, lifetime_limit: 12 },
      projects: { used: 1, limit: 3 },
    } as never)
    mockGetStatus.mockResolvedValue({
      tier: 'free',
      status: 'active',
      display_name: '免费版',
      current_period_end: null,
      days_remaining: null,
      features: {},
      last_expired_plan: 'pro',
      expired_at: '2026-11-17T08:00:00Z',
    })

    renderWithQuery(<QuotaBadge compact />)

    const link = await screen.findByRole('link', { name: 'Pro 已于 11月17日 到期 · 续费 Pro' })
    expect(link).toHaveTextContent('Pro 已到期')
    expect(link).toHaveAttribute('href', '/dashboard/billing?plan=pro&source=renewal_reminder_editor')
  })
})
