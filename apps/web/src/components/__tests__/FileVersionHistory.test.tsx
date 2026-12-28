import { act, render, screen, fireEvent, waitFor, within } from '@testing-library/react'
import { describe, it, expect, vi, beforeEach, afterEach, onTestFinished } from 'vitest'
const { getVersions, getVersionContent, rollback, compare, toastError, upgradeModal, translator, viewport, plan, trackUpgradeClick, trackUpgradeExpose } = vi.hoisted(() => ({
  getVersions: vi.fn(), getVersionContent: vi.fn(), rollback: vi.fn(), compare: vi.fn(),
  toastError: vi.fn(), upgradeModal: vi.fn(), translator: { current: (key: string) => key },
  viewport: { isMobile: true },
  plan: { isPaid: false, resolved: true }, trackUpgradeClick: vi.fn(), trackUpgradeExpose: vi.fn(),
}))
vi.mock('../../hooks/usePaidPlanWhenOpen', () => ({ usePaidPlanWhenOpen: () => ({ ...plan }) }))
vi.mock('../../lib/upgradeAnalytics', () => ({ trackUpgradeClick, trackUpgradeExpose }))
vi.mock('../../hooks/useMediaQuery', () => ({ useIsMobile: () => viewport.isMobile }))
vi.mock('../../lib/api', () => ({ fileVersionApi: { getVersions, getVersionContent, rollback, compare } }))
vi.mock('../../lib/toast', () => ({ toast: { error: toastError, success: vi.fn(), info: vi.fn() } }))
vi.mock('react-i18next', () => ({ useTranslation: () => ({ t: translator.current }) }))
vi.mock('../subscription/UpgradePromptModal', () => ({
  UpgradePromptModal: (props: { open: boolean }) => {
    upgradeModal(props)
    return props.open ? <div data-testid="upgrade-modal" /> : null
  },
}))
import { FileVersionHistory } from '../FileVersionHistory'
import { ApiError } from '../../lib/apiClient'
import versionsZh from '../../../public/locales/zh/versions.json'
import versionsEn from '../../../public/locales/en/versions.json'

const confirmRestore = async () => {
  fireEvent.click(await screen.findByRole('button', { name: 'rollbackConfirmButton' }))
}

const version = (n: number) => ({ id:`version-${n}`,version_number:n,change_type:'edit',change_source:'user',created_at:'2026-10-04T00:00:00Z',word_count:10,lines_added:1,lines_removed:0 })

const deferred = <T,>() => {
  let resolve!: (value: T) => void
  let reject!: (reason?: unknown) => void
  const promise = new Promise<T>((res, rej) => {
    resolve = res
    reject = rej
  })
  return { promise, resolve, reject }
}

describe('FileVersionHistory saved-state boundary', () => {
  beforeEach(() => {
    vi.resetAllMocks()
    translator.current = (key: string) => key
  })
  afterEach(() => { vi.unstubAllGlobals() })

  it('allows restoring the version that matches the current text when there are unsaved changes', async () => {
    getVersions.mockResolvedValue({ total:1, versions:[version(3)], current_version_number: 3 })
    rollback.mockResolvedValue({})
    const onRollback=vi.fn()
    render(<FileVersionHistory fileId="file-1" fileTitle="Draft" hasUnsavedChanges onClose={vi.fn()} onRollback={onRollback} />)
    expect(await screen.findByText('currentText')).toBeInTheDocument()
    fireEvent.click(screen.getByTitle('rollback'))
    await confirmRestore()
    await waitFor(()=>expect(rollback).toHaveBeenCalledWith('file-1',3))
    await waitFor(()=>expect(onRollback).toHaveBeenCalledWith(3))
  })

  it('hides row and preview restore controls on the current version when there are no unsaved changes', async () => {
    getVersions.mockResolvedValue({ total: 2, versions: [version(3), version(2)], current_version_number: 3 })
    getVersionContent.mockResolvedValue({ content: 'Saved v3 text', version_number: 3 })
    render(<FileVersionHistory fileId="file-1" fileTitle="Draft" onClose={vi.fn()} />)
    expect(await screen.findByText('currentText')).toBeInTheDocument()

    // Only v2 (non-current) should expose a row rollback button
    expect(screen.getAllByTitle('rollback')).toHaveLength(1)

    // Opening preview for v3 (current) should also omit the restore button
    fireEvent.click(screen.getAllByTitle('viewContent')[0])
    const preview = await screen.findByTestId('version-preview')
    expect(within(preview).queryByRole('button', { name: 'rollback' })).not.toBeInTheDocument()
  })

  it('still allows closing before restore submission and cancels the pending preparation', async () => {
    const preparing = deferred<void>()
    getVersions.mockResolvedValue({ total: 1, versions: [version(3)] })
    const onClose = vi.fn()
    const { unmount } = render(<FileVersionHistory fileId="file-1" fileTitle="Draft" onClose={onClose} onBeforeRollback={() => preparing.promise} />)
    fireEvent.click(await screen.findByTitle('rollback'))
    await confirmRestore()
    fireEvent.click(screen.getByRole('button', { name: 'common:close' }))
    expect(onClose).toHaveBeenCalledTimes(1)
    unmount()
    await act(async () => { preparing.resolve(); await preparing.promise })
    expect(rollback).not.toHaveBeenCalled()
  })

  it('shows the compareFailed toast and keeps the comparison closed when comparing two versions fails', async () => {
    getVersions.mockResolvedValue({ total:2, versions:[version(2), version(1)] })
    compare.mockRejectedValue(new Error('network down'))
    render(<FileVersionHistory fileId="file-1" fileTitle="Draft" onClose={vi.fn()} />)
    fireEvent.click(await screen.findByText('v2'))
    fireEvent.click(screen.getByText('v1'))
    fireEvent.click(screen.getByRole('button', { name: 'compare' }))
    await waitFor(()=>expect(toastError).toHaveBeenCalledWith('compareFailed'))
    expect(compare).toHaveBeenCalledWith('file-1',1,2)
    // The compare button recovers from its busy state so the author can retry.
    expect(screen.getByRole('button', { name: 'compare' })).not.toBeDisabled()
    expect(screen.queryByText('comparing')).not.toBeInTheDocument()
  })

  it('shows the rollbackFailed toast and does not report a rollback when restoring fails for a non-quota reason', async () => {
    getVersions.mockResolvedValue({ total:1, versions:[version(3)] })
    rollback.mockRejectedValue(new Error('server error'))
    const onRollback=vi.fn()
    render(<FileVersionHistory fileId="file-1" fileTitle="Draft" onClose={vi.fn()} onRollback={onRollback} />)
    fireEvent.click(await screen.findByTitle('rollback'))
    await confirmRestore()
    await waitFor(()=>expect(toastError).toHaveBeenCalledWith('rollbackFailed'))
    expect(rollback).toHaveBeenCalledWith('file-1',3)
    expect(onRollback).not.toHaveBeenCalled()
    expect(getVersions).toHaveBeenCalledTimes(1)
  })

  it('loads additional pages so versions beyond the first 50 remain accessible', async () => {
    const firstPage = Array.from({ length: 50 }, (_, index) => version(51 - index))
    getVersions
      .mockResolvedValueOnce({ total: 51, versions: firstPage })
      .mockResolvedValueOnce({ total: 51, versions: [version(1)] })

    render(<FileVersionHistory fileId="file-1" fileTitle="Draft" onClose={vi.fn()} />)

    expect(await screen.findByText('v2')).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: 'loadMore' }))

    expect(await screen.findByText('v1')).toBeInTheDocument()
    expect(getVersions).toHaveBeenNthCalledWith(1, 'file-1', { limit: 50, offset: 0 })
    expect(getVersions).toHaveBeenNthCalledWith(2, 'file-1', { limit: 50, offset: 50 })
  })

  it('keeps loaded history accessible and lets the next page be retried after failure', async () => {
    getVersions
      .mockResolvedValueOnce({ total: 2, versions: [version(2)] })
      .mockRejectedValueOnce(new Error('transient next-page failure'))
      .mockResolvedValueOnce({ total: 2, versions: [version(1)] })
    render(<FileVersionHistory fileId="file-1" fileTitle="Draft" onClose={vi.fn()} />)
    expect(await screen.findByText('v2')).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: 'loadMore' }))
    expect(await screen.findByText('loadFailed')).toBeInTheDocument()
    expect(screen.getByText('v2')).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: 'loadMore' }))
    expect(await screen.findByText('v1')).toBeInTheDocument()
    expect(screen.queryByText('loadFailed')).not.toBeInTheDocument()
    expect(getVersions).toHaveBeenNthCalledWith(3, 'file-1', { limit: 50, offset: 1 })
  })

  it('does not let a stale request for the previous file replace the current file history', async () => {
    const fileA = deferred<{ total: number; versions: ReturnType<typeof version>[] }>()
    const fileB = deferred<{ total: number; versions: ReturnType<typeof version>[] }>()
    getVersions.mockReturnValueOnce(fileA.promise).mockReturnValueOnce(fileB.promise)

    const { rerender } = render(
      <FileVersionHistory fileId="file-a" fileTitle="A" onClose={vi.fn()} />,
    )
    rerender(<FileVersionHistory fileId="file-b" fileTitle="B" onClose={vi.fn()} />)

    fileB.resolve({ total: 1, versions: [version(2)] })
    expect(await screen.findByText('v2')).toBeInTheDocument()

    fileA.resolve({ total: 1, versions: [version(1)] })
    await waitFor(() => expect(screen.queryByText('v1')).not.toBeInTheDocument())
    expect(screen.getByText('v2')).toBeInTheDocument()
  })

  it('reports when rollback succeeds but the restored state could not be added to history', async () => {
    getVersions.mockResolvedValue({ total: 1, versions: [version(3)] })
    rollback.mockResolvedValue({
      success: true,
      snapshot_created: false,
      version_quota_exceeded: true,
    })

    render(<FileVersionHistory fileId="file-1" fileTitle="Draft" onClose={vi.fn()} />)
    fireEvent.click(await screen.findByTitle('rollback'))
    await confirmRestore()

    await waitFor(() => expect(screen.getByTestId('upgrade-modal')).toBeInTheDocument())
    expect(toastError).not.toHaveBeenCalled()
  })

  it('shows a visible content preview when no external view callback is supplied', async () => {
    getVersions.mockResolvedValue({ total: 1, versions: [version(3)] })
    getVersionContent.mockResolvedValue({ content: 'Historical draft body' })

    render(<FileVersionHistory fileId="file-1" fileTitle="Draft" onClose={vi.fn()} />)
    fireEvent.click(await screen.findByTitle('viewContent'))

    expect(await screen.findByText('Historical draft body')).toBeInTheDocument()
    expect(getVersionContent).toHaveBeenCalledWith('file-1', 3)
  })

  it('keeps the existing external view callback behavior without opening the fallback preview', async () => {
    getVersions.mockResolvedValue({ total: 1, versions: [version(3)] })
    getVersionContent.mockResolvedValue({ content: 'Historical draft body' })
    const onViewContent = vi.fn()

    render(
      <FileVersionHistory
        fileId="file-1"
        fileTitle="Draft"
        onClose={vi.fn()}
        onViewContent={onViewContent}
      />,
    )
    fireEvent.click(await screen.findByTitle('viewContent'))

    await waitFor(() => expect(onViewContent).toHaveBeenCalledWith('Historical draft body', 3))
    expect(screen.queryByText('Historical draft body')).not.toBeInTheDocument()
  })

  it('surfaces content loading failures instead of silently doing nothing', async () => {
    getVersions.mockResolvedValue({ total: 1, versions: [version(3)] })
    getVersionContent.mockRejectedValue(new Error('network down'))

    render(<FileVersionHistory fileId="file-1" fileTitle="Draft" onClose={vi.fn()} />)
    fireEvent.click(await screen.findByTitle('viewContent'))

    await waitFor(() => expect(toastError).toHaveBeenCalledWith('viewContentFailed'))
  })

  it('ignores a completed rollback after navigation to another file', async () => {
    const rollbackResult = deferred<{
      success: boolean
      snapshot_created: boolean
      version_quota_exceeded: boolean
    }>()
    getVersions
      .mockResolvedValueOnce({ total: 1, versions: [version(3)] })
      .mockResolvedValueOnce({ total: 1, versions: [version(8)] })
    rollback.mockReturnValueOnce(rollbackResult.promise)
    const onRollback = vi.fn()

    const { rerender } = render(
      <FileVersionHistory
        fileId="file-a"
        fileTitle="A"
        onClose={vi.fn()}
        onRollback={onRollback}
      />,
    )
    fireEvent.click(await screen.findByTitle('rollback'))
    await confirmRestore()
    await waitFor(() => expect(rollback).toHaveBeenCalledWith('file-a', 3))
    rerender(
      <FileVersionHistory
        fileId="file-b"
        fileTitle="B"
        onClose={vi.fn()}
        onRollback={onRollback}
      />,
    )
    expect(await screen.findByText('v8')).toBeInTheDocument()

    rollbackResult.resolve({
      success: true,
      snapshot_created: false,
      version_quota_exceeded: true,
    })

    await waitFor(() => expect(rollback).toHaveBeenCalledTimes(1))
    expect(onRollback).not.toHaveBeenCalled()
    expect(toastError).not.toHaveBeenCalled()
    expect(screen.queryByTestId('upgrade-modal')).not.toBeInTheDocument()
    expect(getVersions).toHaveBeenCalledTimes(2)
    expect(screen.getByText('v8')).toBeInTheDocument()
  })

  it('keeps a committed rollback alive when the translator identity changes for the same file', async () => {
    const rollbackResult = deferred<{
      success: boolean
      snapshot_created: boolean
      version_quota_exceeded: boolean
    }>()
    getVersions.mockResolvedValue({ total: 1, versions: [version(3)] })
    rollback.mockReturnValueOnce(rollbackResult.promise)
    const onRollback = vi.fn()

    const { rerender } = render(
      <FileVersionHistory
        fileId="file-1"
        fileTitle="Draft"
        onClose={vi.fn()}
        onRollback={onRollback}
      />,
    )
    fireEvent.click(await screen.findByTitle('rollback'))
    await confirmRestore()
    await waitFor(() => expect(rollback).toHaveBeenCalledWith('file-1', 3))
    expect(getVersions).toHaveBeenCalledTimes(1)

    translator.current = (key: string) => `translated:${key}`
    rerender(
      <FileVersionHistory
        fileId="file-1"
        fileTitle="Draft"
        onClose={vi.fn()}
        onRollback={onRollback}
      />,
    )
    expect(screen.getByText('translated:title')).toBeInTheDocument()
    expect(getVersions).toHaveBeenCalledTimes(1)

    await act(async () => {
      rollbackResult.resolve({
        success: true,
        snapshot_created: true,
        version_quota_exceeded: false,
      })
      await rollbackResult.promise
    })

    await waitFor(() => expect(onRollback).toHaveBeenCalledWith(3))
    expect(getVersions).toHaveBeenCalledTimes(2)
  })

  it('clears obsolete comparison activity when navigating to another file', async () => {
    const comparisonResult = deferred<Record<string, never>>()
    getVersions
      .mockResolvedValueOnce({ total: 2, versions: [version(2), version(1)] })
      .mockResolvedValueOnce({ total: 2, versions: [version(8), version(7)] })
    compare.mockReturnValueOnce(comparisonResult.promise)

    const { rerender } = render(
      <FileVersionHistory fileId="file-a" fileTitle="A" onClose={vi.fn()} />,
    )
    fireEvent.click(await screen.findByText('v2'))
    fireEvent.click(screen.getByText('v1'))
    fireEvent.click(screen.getByRole('button', { name: 'compare' }))

    rerender(<FileVersionHistory fileId="file-b" fileTitle="B" onClose={vi.fn()} />)
    expect(await screen.findByText('v8')).toBeInTheDocument()
    comparisonResult.resolve({})

    fireEvent.click(screen.getByText('v8'))
    fireEvent.click(screen.getByText('v7'))
    await waitFor(() => {
      expect(screen.getByRole('button', { name: 'compare' })).not.toBeDisabled()
    })
  })
  describe('how many versions a file keeps', () => {
    beforeEach(() => {
      Object.assign(plan, { isPaid: false, resolved: true })
      translator.current = (key: string, options?: Record<string, unknown>) => {
        const value = key === 'quota.keepsLatest' ? versionsZh.quota.keepsLatest : key
        return value.replace('{{limit}}', String(options?.limit ?? ''))
      }
    })

    it('states the limit and offers a free author the upgrade entry without a dialog', async () => {
      const assign = vi.fn()
      vi.stubGlobal('location', { ...window.location, assign })
      vi.stubGlobal('IntersectionObserver', undefined)
      getVersions.mockResolvedValue({ total: 1, versions: [version(3)], user_version_limit: 10 })
      render(<FileVersionHistory fileId="file-1" fileTitle="Draft" onClose={vi.fn()} />)

      const note = await screen.findByTestId('version-limit-note')
      expect(note).toHaveTextContent('每个文件保留 10 个手动版本，存满后，新版本会替换最早的一个。')
      await waitFor(() => expect(trackUpgradeExpose).toHaveBeenCalledWith('file_version_quota_blocked', 'card', { placement: 'version-history' }))
      expect(screen.queryByTestId('upgrade-modal')).not.toBeInTheDocument()

      fireEvent.click(within(note).getByRole('button', { name: 'quota.keepMore' }))
      expect(trackUpgradeClick).toHaveBeenCalledWith('file_version_quota_blocked', 'primary', 'billing', 'card')
      expect(assign).toHaveBeenCalledWith('/dashboard/billing?source=file_version_quota_blocked')
    })

    it.each([
      ['already on a paid plan', { isPaid: true, resolved: true }],
      ['not known yet', { isPaid: false, resolved: false }],
    ])('states the limit without an upgrade entry when the plan is %s', async (_case, state) => {
      Object.assign(plan, state)
      getVersions.mockResolvedValue({ total: 1, versions: [version(3)], user_version_limit: 100 })
      render(<FileVersionHistory fileId="file-1" fileTitle="Draft" onClose={vi.fn()} />)

      const note = await screen.findByTestId('version-limit-note')
      expect(note).toHaveTextContent('每个文件保留 100 个手动版本')
      expect(within(note).queryByRole('button')).not.toBeInTheDocument()
      expect(trackUpgradeExpose).not.toHaveBeenCalled()
    })

    it.each([['unlimited', { user_version_limit: -1 }], ['missing (older server)', {}]])(
      'shows no limit when it is %s', async (_case, extra) => {
        getVersions.mockResolvedValue({ total: 1, versions: [version(3)], ...extra })
        render(<FileVersionHistory fileId="file-1" fileTitle="Draft" onClose={vi.fn()} />)
        expect(await screen.findByText('v3')).toBeInTheDocument()
        expect(screen.queryByTestId('version-limit-note')).not.toBeInTheDocument()
      })
  })
  describe('version summaries', () => {
    const localeTranslator = (resources: Record<string, unknown>) => (key: string, options?: Record<string, unknown>) => {
      // Summary keys are namespaced (`versions:summary.*`); the component's own keys are not.
      const path = key.includes(':') ? key.split(':')[1] : key
      const value = path.split('.').reduce<unknown>((node, part) => (node as Record<string, unknown> | undefined)?.[part], resources)
      if (typeof value !== 'string') return key
      return value.replace(/\{\{(\w+)\}\}/g, (_, name: string) => String(options?.[name] ?? ''))
    }
    const withSummary = (n: number, change_type: string, change_summary: string, change_source = 'user') => ({ ...version(n), change_type, change_summary, change_source })
    const history = [
      withSummary(9, 'restore', 'Restored from snapshot 3f2b8c1e-9a4d-4e7f-8b21-6c5d4e3f2a10'),
      withSummary(8, 'restore', 'Restored to version 4'),
      withSummary(7, 'ai_edit', 'AI 编辑: 替换, 追加, 插入 等 5 处修改', 'ai'),
      withSummary(6, 'ai_edit', 'AI edit (reviewed)'),
      withSummary(5, 'edit', 'File updated'),
      withSummary(4, 'create', '创建文件'),
      withSummary(3, 'edit', 'Tightened the opening scene'),
      withSummary(2, 'mystery_type', 'Initial version'),
    ]

    it.each([
      ['zh', versionsZh, ['从项目快照恢复', '恢复到版本 4', 'AI 改了 5 处', 'AI 修改（已审阅）'], ['File updated', '创建文件', 'Restored', '替换']],
      ['en', versionsEn, ['Restored from a project snapshot', 'Restored to version 4', 'AI changed 5 places', 'AI edit (reviewed)'], ['File updated', '创建文件', 'AI 编辑', '替换', 'replace']],
    ])('renders system summaries in the %s UI language and keeps user notes', async (_lang, resources, shown, hidden) => {
      translator.current = localeTranslator(resources)
      getVersions.mockResolvedValue({ total: history.length, versions: history })
      const { container } = render(<FileVersionHistory fileId="file-1" fileTitle="Draft" onClose={vi.fn()} />)
      expect(await screen.findByText('v9')).toBeInTheDocument()
      for (const text of shown) expect(screen.getByText(text)).toBeInTheDocument()
      expect(screen.getByText('Tightened the opening scene')).toBeInTheDocument()
      const text = container.textContent ?? ''
      expect(text).not.toContain('3f2b8c1e')
      expect(text).not.toContain('mystery_type')
      for (const fragment of hidden) expect(text).not.toContain(fragment)
    })

    it('labels a version the author saved after reviewing AI changes as reviewed, not as an AI edit', async () => {
      translator.current = localeTranslator(versionsZh)
      getVersions.mockResolvedValue({
        total: 2,
        versions: [
          withSummary(2, 'ai_edit', 'AI edit (reviewed)', 'user'),
          withSummary(1, 'ai_edit', 'AI 编辑: 替换、替换、替换', 'ai'),
        ],
      })
      render(<FileVersionHistory fileId="file-1" fileTitle="Draft" onClose={vi.fn()} />)
      const reviewedRow = (await screen.findByText('v2')).parentElement as HTMLElement
      expect(reviewedRow).toHaveTextContent('审阅后保存')
      expect(reviewedRow).not.toHaveTextContent('AI 编辑')
      const aiRow = screen.getByText('v1').parentElement as HTMLElement
      expect(aiRow).toHaveTextContent('AI 编辑')
      expect(screen.getByText('AI 改了 3 处')).toBeInTheDocument()
    })
  })

  it('gives the preview the whole dialog below 768px instead of squeezing the list beside it', async () => {
    getVersions.mockResolvedValue({ total: 2, versions: [version(3), version(2)] })
    getVersionContent.mockResolvedValue({ content: 'Historical draft body' })
    render(<FileVersionHistory fileId="file-1" fileTitle="Draft" onClose={vi.fn()} />)
    const list = await screen.findByTestId('version-list')
    expect(list).not.toHaveClass('hidden')

    fireEvent.click((await screen.findAllByTitle('viewContent'))[0])
    const preview = await screen.findByTestId('version-preview')
    // Phone: list hidden, preview full width; from md (768px) up the two sit side by side.
    expect(list).toHaveClass('hidden', 'md:block', 'md:w-1/3')
    expect(preview).toHaveClass('w-full', 'md:w-2/3')

    // The previewed version can be restored from the preview itself.
    fireEvent.click(within(preview).getByRole('button', { name: /rollback/ }))
    expect(await screen.findByText('rollbackConfirm')).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: 'common:cancel' }))

    fireEvent.click(screen.getByRole('button', { name: 'closePreview' }))
    await waitFor(() => expect(screen.queryByTestId('version-preview')).not.toBeInTheDocument())
    expect(list).not.toHaveClass('hidden')
  })

  it('returns to the same place in the list after closing a preview on a phone', async () => {
    getVersions.mockResolvedValue({ total: 2, versions: [version(3), version(2)] })
    getVersionContent.mockResolvedValue({ content: 'Historical draft body' })
    render(<FileVersionHistory fileId="file-1" fileTitle="Draft" onClose={vi.fn()} />)
    const list = await screen.findByTestId('version-list')

    // The author scrolled down the history before opening an old version.
    list.scrollTop = 120
    fireEvent.scroll(list)

    fireEvent.click(screen.getAllByTitle('viewContent')[0])
    await screen.findByTestId('version-preview')
    // display:none drops the scroll position in a real browser.
    list.scrollTop = 0

    fireEvent.click(screen.getByRole('button', { name: 'closePreview' }))
    await waitFor(() => expect(screen.queryByTestId('version-preview')).not.toBeInTheDocument())
    expect(list.scrollTop).toBe(120)
  })

  it('keeps where the author scrolled beside an open preview on a wide screen', async () => {
    // 768px and up: the list stays visible next to the preview.
    viewport.isMobile = false
    onTestFinished(() => { viewport.isMobile = true })
    getVersions.mockResolvedValue({ total: 2, versions: [version(3), version(2)] })
    getVersionContent.mockResolvedValue({ content: 'Historical draft body' })
    render(<FileVersionHistory fileId="file-1" fileTitle="Draft" onClose={vi.fn()} />)
    const list = await screen.findByTestId('version-list')

    list.scrollTop = 40
    fireEvent.scroll(list)

    fireEvent.click(screen.getAllByTitle('viewContent')[0])
    await screen.findByTestId('version-preview')
    // Browsing further down the still-visible list while the preview is open.
    list.scrollTop = 60
    fireEvent.scroll(list)

    fireEvent.click(screen.getByRole('button', { name: 'closePreview' }))
    await waitFor(() => expect(screen.queryByTestId('version-preview')).not.toBeInTheDocument())
    expect(list.scrollTop).toBe(60)
  })
})

describe('FileVersionHistory versions replaced by newer ones', () => {
  const gone = () => new ApiError(404, 'ERR_VERSION_NOT_FOUND')
  const list = (...numbers: number[]) => ({ total: numbers.length, versions: numbers.map(version) })

  beforeEach(() => {
    vi.resetAllMocks()
    translator.current = (key: string) => key
    // Wide screen: the list stays beside an open preview.
    viewport.isMobile = false
  })
  afterEach(() => { viewport.isMobile = true })

  it('closes the preview of the oldest version when restoring it made that version give way', async () => {
    getVersions.mockResolvedValueOnce(list(4, 3, 2)).mockResolvedValueOnce(list(5, 4, 3))
    getVersionContent.mockResolvedValue({ content: 'Oldest text' })
    rollback.mockResolvedValue({ snapshot_created: true })
    const onRollback = vi.fn()
    render(<FileVersionHistory fileId="file-1" fileTitle="Draft" onClose={vi.fn()} onRollback={onRollback} />)
    fireEvent.click((await screen.findAllByTitle('viewContent'))[2])
    fireEvent.click(within(await screen.findByTestId('version-preview')).getByRole('button', { name: 'rollback' }))
    await confirmRestore()

    await waitFor(() => expect(onRollback).toHaveBeenCalledWith(2))
    expect(screen.getByText('v5')).toBeInTheDocument()
    expect(screen.queryByTestId('version-preview')).not.toBeInTheDocument()
    expect(toastError).not.toHaveBeenCalled()
  })

  it('says a viewed version is gone, reloads the list and keeps the preview of a version that is still there', async () => {
    getVersions.mockResolvedValueOnce(list(4, 3, 2)).mockResolvedValueOnce(list(5, 4, 3))
    getVersionContent.mockResolvedValueOnce({ content: 'Third text' }).mockRejectedValueOnce(gone())
    render(<FileVersionHistory fileId="file-1" fileTitle="Draft" onClose={vi.fn()} />)
    fireEvent.click((await screen.findAllByTitle('viewContent'))[1])
    await screen.findByText('Third text')
    fireEvent.click(screen.getAllByTitle('viewContent')[2])

    expect(await screen.findByText('v5')).toBeInTheDocument()
    expect(screen.queryByText('v2')).not.toBeInTheDocument()
    expect(screen.getByText('Third text')).toBeInTheDocument()
    expect(toastError.mock.calls).toEqual([['versionGone']])
  })

  it('says a compared version is gone and keeps only the selection still listed', async () => {
    // The reloaded first page stops at v4, so v2 is out of sight whether or not it was the one replaced.
    getVersions
      .mockResolvedValueOnce(list(4, 3, 2))
      .mockResolvedValueOnce({ total: 3, versions: [version(5), version(4)] })
    compare.mockRejectedValue(gone())
    render(<FileVersionHistory fileId="file-1" fileTitle="Draft" onClose={vi.fn()} />)
    fireEvent.click(await screen.findByText('v2'))
    fireEvent.click(screen.getByText('v4'))
    fireEvent.click(screen.getByRole('button', { name: 'compare' }))

    expect(await screen.findByText('v5')).toBeInTheDocument()
    expect(toastError.mock.calls).toEqual([['versionGone']])
    // One selection left: repeating the failed comparison is not offered.
    expect(screen.getByText(/selectOneMoreToCompare/)).toBeInTheDocument()
    expect(screen.queryByRole('button', { name: 'compare' })).not.toBeInTheDocument()
  })

  it('drops the preview and selection of a version that is gone when restored, even beyond the first page', async () => {
    // The reloaded first page stops at v4, so the list alone cannot tell whether v2 still exists.
    getVersions
      .mockResolvedValueOnce(list(4, 3, 2))
      .mockResolvedValueOnce({ total: 3, versions: [version(5), version(4)] })
    getVersionContent.mockResolvedValue({ content: 'Oldest text' })
    rollback.mockRejectedValue(gone())
    const onRollback = vi.fn()
    render(<FileVersionHistory fileId="file-1" fileTitle="Draft" onClose={vi.fn()} onRollback={onRollback} />)
    fireEvent.click(await screen.findByText('v2'))
    fireEvent.click(screen.getAllByTitle('viewContent')[2])
    fireEvent.click(within(await screen.findByTestId('version-preview')).getByRole('button', { name: 'rollback' }))
    await confirmRestore()

    expect(await screen.findByText('v5')).toBeInTheDocument()
    expect(toastError.mock.calls).toEqual([['versionGone']])
    expect(screen.queryByTestId('version-preview')).not.toBeInTheDocument()
    expect(screen.queryByText('selectedVersions')).not.toBeInTheDocument()
    expect(onRollback).not.toHaveBeenCalled()
  })

  it('keeps the preview of an older version that may only sit beyond the reloaded first page', async () => {
    getVersions
      .mockResolvedValueOnce(list(4, 3, 2))
      .mockResolvedValueOnce({ total: 4, versions: [version(5), version(4)] })
    getVersionContent.mockResolvedValue({ content: 'Older text' })
    rollback.mockResolvedValue({ snapshot_created: true })
    render(<FileVersionHistory fileId="file-1" fileTitle="Draft" onClose={vi.fn()} />)
    fireEvent.click((await screen.findAllByTitle('viewContent'))[2])
    fireEvent.click(within(await screen.findByTestId('version-preview')).getByRole('button', { name: 'rollback' }))
    await confirmRestore()

    expect(await screen.findByText('v5')).toBeInTheDocument()
    expect(screen.getByText('Older text')).toBeInTheDocument()
  })
})

describe('FileVersionHistory current-text marker and restore confirmation', () => {
  beforeEach(() => {
    vi.resetAllMocks()
    translator.current = (key: string) => key
  })
  afterEach(() => { vi.unstubAllGlobals() })

  it('marks only the version the server reports as matching the current text', async () => {
    getVersions.mockResolvedValue({ total: 2, versions: [version(4), version(3)], current_version_number: 3 })
    render(<FileVersionHistory fileId="file-1" fileTitle="Draft" onClose={vi.fn()} />)
    const marker = await screen.findByText('currentText')
    expect(marker.closest('[tabindex="0"]')).toHaveTextContent('v3')
    expect(screen.getAllByText('currentText')).toHaveLength(1)
  })

  it.each([
    ['has unsaved-to-history edits', { current_version_number: null }],
    ['comes from an older server without the field', {}],
  ])('shows no current-text marker when the live text %s', async (_label, extra) => {
    getVersions.mockResolvedValue({ total: 1, versions: [version(3)], ...extra })
    render(<FileVersionHistory fileId="file-1" fileTitle="Draft" onClose={vi.fn()} />)
    expect(await screen.findByText('v3')).toBeInTheDocument()
    expect(screen.queryByText('currentText')).not.toBeInTheDocument()
  })

  it('asks in an in-app dialog instead of the native confirm, and cancelling keeps the text', async () => {
    const nativeConfirm = vi.fn(() => true)
    vi.stubGlobal('confirm', nativeConfirm)
    getVersions.mockResolvedValue({ total: 1, versions: [version(3)] })
    render(<FileVersionHistory fileId="file-1" fileTitle="Draft" onClose={vi.fn()} />)
    fireEvent.click(await screen.findByTitle('rollback'))

    expect(await screen.findByText('rollbackConfirm')).toBeInTheDocument()
    fireEvent.click(screen.getByRole('button', { name: 'common:cancel' }))

    await waitFor(() => expect(screen.queryByText('rollbackConfirm')).not.toBeInTheDocument())
    expect(rollback).not.toHaveBeenCalled()
    expect(nativeConfirm).not.toHaveBeenCalled()
  })

  it('closes only the confirmation on Escape and leaves the history open', async () => {
    getVersions.mockResolvedValue({ total: 1, versions: [version(3)] })
    const onClose = vi.fn()
    render(<FileVersionHistory fileId="file-1" fileTitle="Draft" onClose={onClose} />)
    fireEvent.click(await screen.findByTitle('rollback'))
    await screen.findByText('rollbackConfirm')

    fireEvent.keyDown(document, { key: 'Escape' })

    await waitFor(() => expect(screen.queryByText('rollbackConfirm')).not.toBeInTheDocument())
    expect(onClose).not.toHaveBeenCalled()
    expect(rollback).not.toHaveBeenCalled()
  })

  it('renders line counts once, without a doubled +/- sign next to the icons', async () => {
    const zhTemplates: Record<string, string> = { linesAdded: '{{count}} 行', linesRemoved: '{{count}} 行' }
    translator.current = ((key: string, options?: { count?: number }) =>
      zhTemplates[key]?.replace('{{count}}', String(options?.count)) ?? key) as (key: string) => string
    getVersions.mockResolvedValue({
      total: 1,
      versions: [{ ...version(3), lines_added: 35, lines_removed: 2 }],
    })
    render(<FileVersionHistory fileId="file-1" fileTitle="Draft" onClose={vi.fn()} />)
    const added = await screen.findByText('35 行')
    expect(added.textContent).toBe('35 行')
    expect(document.body.textContent).not.toMatch(/[+-]\s*\d+ 行/)
  })

  it('shows version summaries in plain language instead of raw markers', async () => {
    getVersions.mockResolvedValue({
      total: 1,
      versions: [{ ...version(3), change_summary: 'Before restoring version 2' }],
    })
    render(<FileVersionHistory fileId="file-1" fileTitle="Draft" onClose={vi.fn()} />)
    expect(await screen.findByText('versions:summary.beforeRestore')).toBeInTheDocument()
    expect(screen.queryByText('Before restoring version 2')).not.toBeInTheDocument()
  })

  it('preserves row DOM identity and keyboard focus when selecting a version', async () => {
    getVersions.mockResolvedValue({ total: 2, versions: [version(3), version(2)] })
    render(<FileVersionHistory fileId="file-1" fileTitle="Draft" onClose={vi.fn()} />)
    const row = (await screen.findByText('v3')).closest('[tabindex="0"]') as HTMLElement
    row.focus()
    expect(document.activeElement).toBe(row)

    fireEvent.keyDown(row, { key: 'Enter' })

    expect(await screen.findByText('selectedVersions')).toBeInTheDocument()
    expect(screen.getByText(/selectOneMoreToCompare/)).toBeInTheDocument()
    expect(row.isConnected).toBe(true)
    expect(document.activeElement).toBe(row)

    fireEvent.click(screen.getByRole('button', { name: 'clearSelection' }))
    expect(screen.queryByText('selectedVersions')).not.toBeInTheDocument()
  })

  it('uses the Feather icon instead of Bot for AI-authored versions', async () => {
    getVersions.mockResolvedValue({
      total: 1,
      versions: [{ ...version(2), change_type: 'ai_edit', change_source: 'ai' }],
    })
    render(
      <FileVersionHistory fileId="file-1" fileTitle="Draft" onClose={vi.fn()} />,
    )
    await screen.findByText('v2')
    const dialog = screen.getByRole('dialog')
    expect(dialog.querySelector('svg.lucide-feather')).not.toBeNull()
    expect(dialog.querySelector('svg.lucide-bot')).toBeNull()
  })
})
