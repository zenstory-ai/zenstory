import { render, screen, fireEvent, waitFor } from '@testing-library/react'
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import * as React from 'react'

const mockNavigate = vi.fn()
const mockExportDrafts = vi.fn()
const { mockToastError, mockToastSuccess, mockToastInfo, mockHandleApiError, mockLoggerError } = vi.hoisted(() => ({
  mockToastError: vi.fn(),
  mockToastSuccess: vi.fn(),
  mockToastInfo: vi.fn(),
  mockHandleApiError: vi.fn((error: unknown) => (error instanceof Error ? error.message : 'Unknown error')),
  mockLoggerError: vi.fn(),
}))

let mockCurrentProjectId: string | null = null
let mockCurrentProject: { id: string; project_type: string } | null = null
let mockIsMobile = false
let mockExportLoading = false
const defaultSub = {
  tier: 'free', status: 'none', display_name: '免费版', display_name_en: 'Free',
  current_period_end: null, days_remaining: null, features: {},
}
let mockSubscriptionStatus = { ...defaultSub }

const headerTranslations: Record<string, string> = {
  'editor:header.helpDocs': '帮助文档',
  'common:feedback.entry': '问题反馈',
  'editor:header.export': '导出正文（TXT）',
  'editor:header.exportScript': '导出整部剧本（TXT）',
  'common:loading': '加载中…',
  'dashboard:billing.ctaUpgradePro': '升级专业版',
}

vi.mock('react-router-dom', () => ({ useNavigate: () => mockNavigate }))
vi.mock('react-i18next', () => ({
  useTranslation: () => ({
    t: (key: string, fallbackOrOptions?: string | Record<string, unknown>, maybeOptions?: Record<string, unknown>) => {
      const options = (typeof fallbackOrOptions === 'object' && fallbackOrOptions !== null ? fallbackOrOptions : maybeOptions) ?? {}
      const fallback = typeof fallbackOrOptions === 'string'
        ? fallbackOrOptions
        : typeof options.defaultValue === 'string' ? options.defaultValue : headerTranslations[key] ?? key
      return Object.keys(options).reduce((res, k) => res.replace(new RegExp(`{{\\s*${k}\\s*}}`, 'g'), String(options[k])), fallback)
    },
  }),
}))
vi.mock('@tanstack/react-query', () => ({ useQuery: () => ({ data: mockSubscriptionStatus, isLoading: false }) }))
vi.mock('lucide-react', () => {
  const icon = (id: string, label: string) => () => React.createElement('svg', { 'data-testid': id }, label)
  return {
    Settings: icon('settings-icon', 'Settings'), MoreHorizontal: icon('more-actions-icon', 'MoreHorizontal'),
    Menu: icon('menu-icon', 'Menu'), X: icon('x-icon', 'X'), Download: icon('download-icon', 'Download'),
    Loader2: icon('loader-icon', 'Loading'), CreditCard: icon('subscription-icon', 'CreditCard'),
    BarChart3: icon('analytics-icon', 'Analytics'), BookOpen: icon('help-docs-icon', 'HelpDocs'),
    Bug: icon('feedback-icon', 'Bug'), FileText: icon('file-text-icon', 'FileText'), Sparkles: icon('sparkles-icon', 'Sparkles'),
  }
})
vi.mock('../Logo', () => ({
  Logo: ({ className }: { className?: string }) => React.createElement('div', { 'data-testid': 'logo', className }, 'Logo'),
  LogoMark: ({ className }: { className?: string }) => React.createElement('div', { 'data-testid': 'logo-mark', className }, 'LogoMark'),
}))
vi.mock('../ProjectSwitcher', () => ({
  ProjectSwitcher: () => React.createElement('div', { 'data-testid': 'project-switcher' }, 'ProjectSwitcher'),
}))
vi.mock('../SettingsDialog', () => ({
  SettingsDialog: ({ isOpen, onClose }: { isOpen: boolean; onClose: () => void }) =>
    isOpen ? React.createElement('div', { 'data-testid': 'settings-dialog' }, React.createElement('button', { onClick: onClose }, 'Close Settings')) : null,
}))
vi.mock('../UserMenu', () => ({
  UserMenu: () => React.createElement('div', { 'data-testid': 'user-menu' }, 'UserMenu'),
  UserMenuMobile: ({ onLogout }: { onLogout: () => void }) =>
    React.createElement('div', { 'data-testid': 'user-menu-mobile' }, React.createElement('button', { onClick: onLogout }, 'Logout')),
}))
vi.mock('../feedback/FeedbackDialog', () => ({
  FeedbackDialog: ({ open }: { open: boolean }) =>
    open ? React.createElement('div', { 'data-testid': 'feedback-dialog' }, 'FeedbackDialog') : null,
}))
vi.mock('../../contexts/ProjectContext', () => ({
  useProject: () => ({ currentProjectId: mockCurrentProjectId, currentProject: mockCurrentProject }),
}))
vi.mock('../../hooks/useMediaQuery', () => ({ useIsMobile: vi.fn(() => mockIsMobile) }))
vi.mock('../../hooks/useExport', () => ({ useExport: vi.fn(() => ({ exportDrafts: mockExportDrafts, loading: mockExportLoading })) }))
vi.mock('../../lib/toast', () => ({ toast: { error: mockToastError, success: mockToastSuccess, info: mockToastInfo } }))
vi.mock('../../lib/errorHandler', () => ({ handleApiError: (e: unknown) => mockHandleApiError(e), toUserErrorMessage: (m: string) => m }))
vi.mock('../../lib/logger', () => {
  const logger = { debug: vi.fn(), info: vi.fn(), warn: vi.fn(), error: (...a: unknown[]) => mockLoggerError(...a), log: vi.fn() }
  return { logger, default: logger }
})

import { Header } from '../Header'
import { ApiError } from '../../lib/apiClient'

describe('Header', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    mockCurrentProjectId = null
    mockCurrentProject = null
    mockIsMobile = false
    mockExportLoading = false
    mockSubscriptionStatus = { ...defaultSub }
  })

  afterEach(() => {
    mockCurrentProjectId = null
    mockIsMobile = false
  })

  it('renders header structure, responsive logos, styling, and desktop controls', () => {
    render(<Header />)
    const header = screen.getByRole('banner')
    expect(header.tagName).toBe('HEADER')
    expect(header).toHaveClass('h-12', 'flex', 'items-center', 'px-2', 'md:px-4', 'justify-between', 'shrink-0')
    expect(screen.getByTestId('project-switcher')).toBeInTheDocument()
    expect(screen.getByTestId('user-menu')).toBeInTheDocument()
    expect(screen.getByTestId('settings-button')).toBeInTheDocument()
    expect(screen.getByTestId('logo').parentElement).toHaveClass('max-[380px]:hidden')
    expect(screen.getByTestId('logo-mark').parentElement).toHaveClass('hidden', 'max-[380px]:block')

    const logoButton = screen.getByTestId('header-logo-button')
    expect(logoButton).toHaveClass('md:px-0')
    fireEvent.click(logoButton)
    expect(mockNavigate).toHaveBeenCalledWith('/dashboard')

    const subEntry = screen.getByTestId('header-subscription-entry')
    expect(subEntry).toHaveAttribute('title')
    expect(screen.getByTestId('subscription-icon')).toBeInTheDocument()
    expect(subEntry).not.toHaveTextContent('订阅权益')
    fireEvent.click(subEntry)
    expect(mockNavigate).toHaveBeenCalledWith('/dashboard/billing')

    expect(screen.getByTestId('user-menu').closest('div[class*="items-center"]')).toHaveClass('hidden', 'md:flex')
    expect(screen.getByTestId('menu-icon').closest('div[class*="items-center"]')).toHaveClass('flex', 'md:hidden')
    expect(screen.queryByTestId('user-menu-mobile')).not.toBeInTheDocument()
    expect(screen.queryByTestId('settings-dialog')).not.toBeInTheDocument()
    expect(screen.queryByTestId('feedback-dialog')).not.toBeInTheDocument()
  })

  describe('Project Actions & Settings Dialog', () => {
    it('more menu exposes only help docs and feedback (never retired stats or current-file download)', async () => {
      mockCurrentProjectId = 'project-123'
      render(<Header />)
      fireEvent.click(screen.getByTestId('header-more-actions'))
      expect(screen.queryByText('项目统计')).not.toBeInTheDocument()
      expect(screen.queryByText('下载当前文件（TXT）')).not.toBeInTheDocument()

      fireEvent.click(screen.getByText('帮助文档'))
      expect(mockNavigate).toHaveBeenCalledWith('/docs')

      fireEvent.click(screen.getByTestId('header-more-actions'))
      fireEvent.click(screen.getByText('问题反馈'))
      await waitFor(() => expect(screen.getByTestId('feedback-dialog')).toBeInTheDocument())
    })

    it('shows export button only with a project, adapts label for screenplay vs novel, and shows busy state', () => {
      const { unmount } = render(<Header />)
      expect(screen.queryByTestId('download-icon')).not.toBeInTheDocument()
      unmount()

      mockCurrentProjectId = 'project-123'
      mockCurrentProject = { id: 'project-123', project_type: 'screenplay' }
      const r1 = render(<Header />)
      expect(screen.getByRole('button', { name: '导出整部剧本（TXT）' })).toBeInTheDocument()
      expect(screen.queryByRole('button', { name: '导出正文（TXT）' })).not.toBeInTheDocument()
      r1.unmount()

      mockCurrentProject = { id: 'project-123', project_type: 'novel' }
      mockExportLoading = true
      render(<Header />)
      const btn = screen.getByRole('button', { name: '导出正文（TXT）' })
      expect(btn).toBeDisabled()
      expect(btn).toHaveAttribute('aria-busy', 'true')
      expect(btn).toHaveAttribute('title')
      expect(btn.querySelector('[role="status"]')).toBeInTheDocument()
    })

    it('gives the way out instead of a success claim when exporting inside another app', async () => {
      const userAgent = vi.spyOn(navigator, 'userAgent', 'get').mockReturnValue(
        'Mozilla/5.0 (iPhone; CPU iPhone OS 17_4 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Mobile/15E148 MicroMessenger/8.0.47',
      )
      mockCurrentProjectId = 'project-123'
      render(<Header />)
      fireEvent.click(screen.getByTestId('download-icon').closest('button')!)
      await waitFor(() => expect(mockToastInfo).toHaveBeenCalledWith('common:exportInAppBrowserHint', { long: true }))
      expect(mockToastSuccess).not.toHaveBeenCalled()
      userAgent.mockRestore()
    })

    it('confirms a screenplay export with the screenplay copy', async () => {
      mockCurrentProjectId = 'project-123'
      mockCurrentProject = { id: 'project-123', project_type: 'screenplay' }
      render(<Header />)
      fireEvent.click(screen.getByTestId('download-icon').closest('button')!)
      await waitFor(() => expect(mockToastSuccess).toHaveBeenCalledTimes(1))
      expect(mockToastSuccess).not.toHaveBeenCalledWith('正文已导出为 TXT 文件')
    })

    it('handles export success, generic error toast, and 402 upgrade modal without duplicate toast', async () => {
      mockCurrentProjectId = 'project-123'
      const { unmount } = render(<Header />)
      fireEvent.click(screen.getByTestId('download-icon').closest('button')!)
      await waitFor(() => {
        expect(mockExportDrafts).toHaveBeenCalled()
        expect(mockToastSuccess).toHaveBeenCalledWith('正文已导出为 TXT 文件')
      })
      unmount()

      vi.clearAllMocks()
      const genericErr = new Error('ERR_QUOTA_EXPORT_FORMAT_RESTRICTED')
      mockExportDrafts.mockRejectedValueOnce(genericErr)
      mockHandleApiError.mockReturnValueOnce('Plan does not support this export format')
      const r2 = render(<Header />)
      fireEvent.click(screen.getByTestId('download-icon').closest('button')!)
      await waitFor(() => {
        expect(mockHandleApiError).toHaveBeenCalledWith(genericErr)
        expect(mockLoggerError).toHaveBeenCalledWith('Export failed', genericErr)
        expect(mockToastError).toHaveBeenCalledWith('Plan does not support this export format')
      })
      expect(mockToastSuccess).not.toHaveBeenCalled()
      r2.unmount()

      vi.clearAllMocks()
      const planErr = new ApiError(402, 'ERR_QUOTA_EXPORT_FORMAT_RESTRICTED')
      mockExportDrafts.mockRejectedValueOnce(planErr)
      render(<Header />)
      fireEvent.click(screen.getByTestId('download-icon').closest('button')!)
      await waitFor(() => {
        expect(mockLoggerError).toHaveBeenCalledWith('Export failed', planErr)
        expect(screen.getByRole('dialog')).toBeInTheDocument()
        expect(screen.getByText('升级专业版')).toBeInTheDocument()
      })
      expect(mockToastError).not.toHaveBeenCalled()
    })

    it('opens and closes settings dialog', async () => {
      render(<Header />)
      fireEvent.click(screen.getByTestId('settings-button'))
      await waitFor(() => expect(screen.getByTestId('settings-dialog')).toBeInTheDocument())
      fireEvent.click(screen.getByText('Close Settings'))
      await waitFor(() => expect(screen.queryByTestId('settings-dialog')).not.toBeInTheDocument())
    })
  })

  describe('Mobile Layout', () => {
    beforeEach(() => { mockIsMobile = true })

    it('toggles mobile menu, closes via X/backdrop/settings, navigates to docs, and hides retired items', async () => {
      mockCurrentProjectId = 'project-123'
      render(<Header />)
      const openMenu = () => fireEvent.click(screen.getByTestId('menu-icon').closest('button')!)

      openMenu()
      await waitFor(() => {
        expect(screen.getByTestId('x-icon')).toBeInTheDocument()
        expect(screen.getByTestId('user-menu-mobile')).toBeInTheDocument()
        expect(screen.getByTestId('header-subscription-entry-mobile')).toBeInTheDocument()
        expect(screen.getAllByTestId('download-icon').length).toBeGreaterThan(0)
        expect(document.getElementById('header-mobile-menu')).toBeInTheDocument()
      })
      expect(screen.queryByTestId('project-dashboard-button-mobile')).not.toBeInTheDocument()
      expect(document.getElementById('header-mobile-menu')).not.toHaveTextContent('下载当前文件（TXT）')

      fireEvent.click(screen.getByTestId('x-icon').closest('button')!)
      await waitFor(() => expect(screen.getByTestId('menu-icon')).toBeInTheDocument())

      openMenu()
      const backdrop = await screen.findByTestId('mobile-menu-backdrop')
      expect(backdrop).toHaveClass('z-[55]')
      expect(document.getElementById('header-mobile-menu')?.parentElement).toHaveClass('overflow-y-auto', 'z-[60]')
      fireEvent.click(backdrop)
      await waitFor(() => expect(screen.queryByTestId('mobile-menu-backdrop')).not.toBeInTheDocument())

      openMenu()
      await waitFor(() => expect(screen.getByTestId('help-docs-button-mobile')).toBeInTheDocument())
      fireEvent.click(screen.getByTestId('help-docs-button-mobile'))
      expect(mockNavigate).toHaveBeenCalledWith('/docs')

      openMenu()
      await waitFor(() => expect(screen.getByTestId('user-menu-mobile')).toBeInTheDocument())
      const settingsButtons = screen.getAllByTestId('settings-button')
      fireEvent.click(settingsButtons.find((btn) => btn.closest('[class*="flex-col"]')) || settingsButtons[settingsButtons.length - 1])
      await waitFor(() => expect(screen.getByTestId('menu-icon')).toBeInTheDocument())
    })

    it('omits export without project, keeps menu open on mobile export error, and avoids calc/overflow clipping on switcher', async () => {
      const { unmount } = render(<Header />)
      const switcherSlot = screen.getByTestId('project-switcher').parentElement as HTMLElement
      expect(switcherSlot).toHaveClass('min-w-0', 'flex-1', 'md:flex-none', 'md:max-w-[420px]')
      expect(switcherSlot.className).not.toMatch(/calc\(/)
      for (let el: HTMLElement | null = switcherSlot; el && el.tagName !== 'HEADER'; el = el.parentElement) {
        expect(el.className).not.toMatch(/overflow-hidden/)
      }
      const menuGroup = screen.getByTestId('menu-icon').closest('div') as HTMLElement
      expect(menuGroup).toHaveClass('shrink-0')
      expect(menuGroup.contains(switcherSlot)).toBe(false)

      fireEvent.click(screen.getByTestId('menu-icon').closest('button')!)
      await waitFor(() => expect(screen.getByTestId('user-menu-mobile')).toBeInTheDocument())
      expect(screen.queryByTestId('download-icon')).not.toBeInTheDocument()
      unmount()

      mockCurrentProjectId = 'project-123'
      mockExportDrafts.mockRejectedValueOnce(new Error('ERR_EXPORT_NO_DRAFTS'))
      mockHandleApiError.mockReturnValueOnce('No content found in this project')
      render(<Header />)
      fireEvent.click(screen.getByTestId('menu-icon').closest('button')!)
      await waitFor(() => expect(screen.getByTestId('x-icon')).toBeInTheDocument())
      const dropdown = screen.getByTestId('user-menu-mobile').closest('[class*="flex-col"]')
      const exportBtn = Array.from(dropdown?.querySelectorAll('button') || []).find((b) => b.querySelector('[data-testid="download-icon"]'))
      fireEvent.click(exportBtn!)
      await waitFor(() => expect(mockToastError).toHaveBeenCalledWith('No content found in this project'))
      expect(screen.getByTestId('x-icon')).toBeInTheDocument()
    })
  })
})
