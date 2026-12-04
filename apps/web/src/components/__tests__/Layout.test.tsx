import { render, screen, fireEvent, waitFor } from '@testing-library/react'
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import * as React from 'react'
import { MemoryRouter } from 'react-router-dom'

const mockOpenSearch = vi.fn()
const mockCloseSearch = vi.fn()
const mockToggleSearch = vi.fn()
const mockSetActivePanel = vi.fn()
const mockSwitchToEditor = vi.fn()
const mockSetGroupLayout = vi.fn()
const mockGetGroupLayout = vi.fn(() => ({}))

let mockIsMobile = false
let mockIsTablet = false
let mockActivePanel: 'files' | 'editor' | 'chat' = 'editor'
let mockCurrentProjectId: string | null = null

vi.mock('../../hooks/useMediaQuery', () => ({ useIsMobile: vi.fn(() => mockIsMobile), useIsTablet: vi.fn(() => mockIsTablet) }))
vi.mock('../../contexts/MobileLayoutContext', () => ({
  useMobileLayout: () => ({
    activePanel: mockActivePanel, setActivePanel: mockSetActivePanel, switchToEditor: mockSwitchToEditor,
    switchToFiles: vi.fn(), switchToChat: vi.fn(), isMobile: mockIsMobile,
  }),
  MobileLayoutProvider: ({ children }: { children: React.ReactNode }) => children,
}))
vi.mock('../../contexts/FileSearchContext', () => ({
  useFileSearchContext: () => ({ isSearchOpen: false, openSearch: mockOpenSearch, closeSearch: mockCloseSearch, toggleSearch: mockToggleSearch }),
  FileSearchProvider: ({ children }: { children: React.ReactNode }) => children,
}))
vi.mock('../../contexts/ProjectContext', () => ({
  useProject: () => ({
    currentProjectId: mockCurrentProjectId, project: null, isLoading: false, error: null,
    refetchProject: vi.fn(), selectedFile: null, setSelectedFile: vi.fn(),
    createProject: vi.fn(), updateProject: vi.fn(), deleteProject: vi.fn(),
  }),
  ProjectProvider: ({ children }: { children: React.ReactNode }) => children,
}))
vi.mock('../../contexts/MaterialAttachmentContext', () => ({
  useMaterialAttachment: () => ({ addMaterial: vi.fn(), removeMaterial: vi.fn() }),
  MaterialAttachmentProvider: ({ children }: { children: React.ReactNode }) => children,
}))
vi.mock('../Header', () => ({ Header: () => React.createElement('header', { 'data-testid': 'header' }, 'Header') }))
vi.mock('../BottomTabs', () => ({
  BottomTabs: ({ activeTab, onTabChange }: { activeTab: string; onTabChange: (tab: string) => void }) =>
    React.createElement(
      'nav', { 'data-testid': 'bottom-tabs' },
      React.createElement('button', { onClick: () => onTabChange('files') }, 'Files'),
      React.createElement('button', { onClick: () => onTabChange('editor') }, 'Editor'),
      React.createElement('button', { onClick: () => onTabChange('chat') }, 'Chat'),
      React.createElement('span', null, `Active: ${activeTab}`),
    ),
}))
vi.mock('react-resizable-panels', () => ({
  Panel: ({ children, id, defaultSize, minSize }: { children: React.ReactNode; id?: string; defaultSize?: number | string; minSize?: number | string }) =>
    React.createElement('div', { 'data-testid': 'panel', 'data-panel-id': id, 'data-default-size': defaultSize, 'data-min-size': minSize }, children),
  Group: ({ children, groupRef, disabled, className, onTouchStart, onTouchEnd }: {
    children: React.ReactNode
    groupRef?: React.Ref<{ getLayout: () => Record<string, number>; setLayout: (l: Record<string, number>) => Record<string, number> }>
    disabled?: boolean; className?: string; onTouchStart?: React.TouchEventHandler<HTMLDivElement>; onTouchEnd?: React.TouchEventHandler<HTMLDivElement>
  }) => {
    React.useImperativeHandle(groupRef, () => ({
      getLayout: mockGetGroupLayout,
      setLayout: (layout: Record<string, number>) => { mockSetGroupLayout(layout); return layout },
    }))
    return React.createElement('div', { 'data-testid': 'group', 'data-disabled': disabled ? 'true' : 'false', className, onTouchStart, onTouchEnd }, children)
  },
  Separator: () => React.createElement('div', { 'data-testid': 'separator' }),
}))
vi.mock('react-i18next', async () => (await import('../../test/mocks')).i18nFallbackMock)

import { Layout } from '../Layout'
import { requestChatOnOpen } from '../../lib/pendingInspiration'

const middlePanel = React.createElement('div', { 'data-testid': 'middle-panel' }, 'Middle Panel')
const rightPanel = React.createElement('div', { 'data-testid': 'right-panel' }, 'Right Panel')

const renderWithRouter = (ui: React.ReactElement) =>
  render(ui, { wrapper: ({ children }) => <MemoryRouter initialEntries={['/project/test-project-id']}>{children}</MemoryRouter> })

const createLifecycleProbe = (testId: string, onMount: () => void, onUnmount: () => void) => {
  const Probe: React.FC = () => {
    const [count, setCount] = React.useState(0)
    React.useEffect(() => { onMount(); return () => { onUnmount() } }, [])
    return <button type="button" data-testid={testId} onClick={() => setCount((c) => c + 1)}>{`${testId}:${count}`}</button>
  }
  return Probe
}

describe('Layout', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    mockIsMobile = false
    mockIsTablet = false
    mockActivePanel = 'editor'
    mockCurrentProjectId = null
  })

  afterEach(() => {
    mockIsMobile = false
    mockIsTablet = false
    mockActivePanel = 'editor'
  })

  describe('Desktop & Tablet Layout', () => {
    it.each([
      { label: 'desktop', isTablet: false, defaultSizes: ['20%', '48%', '32%'], minSizes: ['180', '30%', '300'] },
      { label: 'tablet', isTablet: true, defaultSizes: ['25%', '40%', '35%'], minSizes: ['20%', '30%', '280'] },
    ])('renders three panels with explicit sizes for $label', ({ isTablet, defaultSizes, minSizes }) => {
      mockIsTablet = isTablet
      renderWithRouter(<Layout middle={middlePanel} right={rightPanel} />)
      const panels = screen.getAllByTestId('panel')
      expect(panels).toHaveLength(3)
      expect(panels.map((p) => p.dataset.defaultSize)).toEqual(defaultSizes)
      expect(panels.map((p) => p.dataset.minSize)).toEqual(minSizes)
      expect(panels[1]).toHaveTextContent('Middle Panel')
      expect(panels[2]).toHaveTextContent('Right Panel')
      expect(screen.getAllByTestId('separator')).toHaveLength(2)
      expect(screen.getByTestId('group')).toBeInTheDocument()
      expect(screen.getByTestId('header').tagName).toBe('HEADER')
      expect(screen.getByTestId('header').closest('div')).toHaveClass('h-dvh', 'fixed', 'inset-0')
      expect(screen.getByTestId('header').closest('div')).not.toHaveClass('w-screen')
      expect(screen.queryByTestId('bottom-tabs')).not.toBeInTheDocument()
      expect(document.getElementById('files-panel')).toBeNull()
      expect(document.activeElement).toBe(document.body)
    })

    it('handles Cmd/Ctrl+K search shortcut, ignores other keys, and removes listener on unmount', async () => {
      const removeSpy = vi.spyOn(window, 'removeEventListener')
      const { unmount } = renderWithRouter(<Layout middle={middlePanel} right={rightPanel} />)

      fireEvent.keyDown(window, { metaKey: true, key: 'k' })
      fireEvent.keyDown(window, { metaKey: true, key: 'K' })
      fireEvent.keyDown(window, { ctrlKey: true, key: 'k' })
      await waitFor(() => expect(mockToggleSearch).toHaveBeenCalledTimes(3))

      mockToggleSearch.mockClear()
      fireEvent.keyDown(window, { key: 'k' })
      fireEvent.keyDown(window, { metaKey: true, key: 'p' })
      expect(mockToggleSearch).not.toHaveBeenCalled()

      unmount()
      expect(removeSpy).toHaveBeenCalledWith('keydown', expect.any(Function))
      removeSpy.mockRestore()
    })
  })

  describe('Mobile Layout', () => {
    beforeEach(() => { mockIsMobile = true })

    it('opens AI tab for fresh dashboard idea or one-shot requestChatOnOpen, and ignores stale idea', () => {
      mockCurrentProjectId = 'project-with-idea'
      localStorage.setItem('zenstory_inspiration_project-with-idea', JSON.stringify({ content: '写一篇反转短篇', projectType: 'short', timestamp: Date.now() }))
      const r1 = renderWithRouter(<Layout middle={middlePanel} right={rightPanel} />)
      expect(mockSetActivePanel).toHaveBeenCalledWith('chat')
      r1.unmount()

      mockSetActivePanel.mockClear()
      localStorage.setItem('zenstory_inspiration_project-with-idea', JSON.stringify({ content: '写一篇反转短篇', timestamp: Date.now() - 10 * 60 * 1000 }))
      const r2 = renderWithRouter(<Layout middle={middlePanel} right={rightPanel} />)
      expect(mockSetActivePanel).not.toHaveBeenCalled()
      r2.unmount()

      mockCurrentProjectId = 'project-without-idea'
      requestChatOnOpen('project-without-idea')
      const r3 = renderWithRouter(<Layout middle={middlePanel} right={rightPanel} />)
      expect(mockSetActivePanel).toHaveBeenCalledWith('chat')
      r3.unmount()

      mockSetActivePanel.mockClear()
      renderWithRouter(<Layout middle={middlePanel} right={rightPanel} />)
      expect(mockSetActivePanel).not.toHaveBeenCalled()
    })

    it.each(['editor', 'files', 'chat'] as const)('exposes only activePanel=%s without aria-hidden/inert', async (panel) => {
      mockActivePanel = panel
      renderWithRouter(<Layout middle={middlePanel} right={rightPanel} />)

      expect(screen.getByTestId('bottom-tabs')).toBeInTheDocument()
      expect(screen.getByText(`Active: ${panel}`)).toBeInTheDocument()
      expect(screen.getByTestId('header').closest('div')).toHaveClass('h-dvh', 'fixed', 'inset-0')
      expect(screen.getByTestId('middle-panel').closest('main')).toHaveClass('pb-14')
      expect(screen.getAllByRole('tabpanel', { hidden: true })).toHaveLength(3)

      const ids = { files: 'files-panel', editor: 'editor-panel', chat: 'chat-panel' } as const
      for (const [key, id] of Object.entries(ids)) {
        const el = document.getElementById(id)
        expect(el).not.toBeNull()
        if (key === panel) {
          expect(el).not.toHaveAttribute('inert')
          expect(el).toHaveAttribute('aria-hidden', 'false')
        } else {
          expect(el).toHaveAttribute('inert')
        }
      }
      if (panel === 'files') {
        await waitFor(() => expect(document.getElementById('files-panel')?.querySelector('.animate-spin')).toBeNull())
      }
    })

    it('switches tabs via BottomTabs, supports Cmd/Ctrl+K, and cleans up keydown listener', async () => {
      const removeSpy = vi.spyOn(window, 'removeEventListener')
      const { unmount } = renderWithRouter(<Layout middle={middlePanel} right={rightPanel} />)
      fireEvent.click(screen.getByRole('button', { name: 'Files' }))
      await waitFor(() => expect(mockSetActivePanel).toHaveBeenCalledWith('files'))

      fireEvent.keyDown(window, { metaKey: true, key: 'k' })
      fireEvent.keyDown(window, { ctrlKey: true, key: 'k' })
      await waitFor(() => expect(mockToggleSearch).toHaveBeenCalledTimes(2))

      unmount()
      expect(removeSpy).toHaveBeenCalledWith('keydown', expect.any(Function))
      removeSpy.mockRestore()
    })
  })

  describe('Responsive Transitions', () => {
    it('never unmounts chatPanel or editor across mobile <-> tablet <-> desktop transitions', async () => {
      const chatMount = vi.fn(), chatUnmount = vi.fn(), editorMount = vi.fn(), editorUnmount = vi.fn()
      const ChatProbe = createLifecycleProbe('chat-probe', chatMount, chatUnmount)
      const EditorProbe = createLifecycleProbe('editor-probe', editorMount, editorUnmount)

      mockIsMobile = true; mockIsTablet = false; mockActivePanel = 'chat'
      const { rerender, unmount } = renderWithRouter(<Layout middle={<EditorProbe />} right={<ChatProbe />} />)
      expect(screen.getByTestId('bottom-tabs')).toBeInTheDocument()
      expect(screen.queryAllByTestId('separator')).toHaveLength(0)
      expect(screen.getByTestId('group')).toHaveAttribute('data-disabled', 'true')

      fireEvent.click(screen.getByTestId('chat-probe'))
      fireEvent.click(screen.getByTestId('editor-probe'))

      const assertPreserved = () => {
        expect(chatMount).toHaveBeenCalledTimes(1); expect(chatUnmount).toHaveBeenCalledTimes(0)
        expect(editorMount).toHaveBeenCalledTimes(1); expect(editorUnmount).toHaveBeenCalledTimes(0)
        expect(screen.getByTestId('chat-probe')).toHaveTextContent('chat-probe:1')
        expect(screen.getByTestId('editor-probe')).toHaveTextContent('editor-probe:1')
      }

      // mobile -> tablet
      mockIsMobile = false; mockIsTablet = true
      rerender(<Layout middle={<EditorProbe />} right={<ChatProbe />} />)
      assertPreserved()
      expect(screen.queryByTestId('bottom-tabs')).not.toBeInTheDocument()
      expect(screen.getAllByTestId('separator')).toHaveLength(2)
      expect(screen.getByTestId('group')).toHaveAttribute('data-disabled', 'false')
      expect(mockSetGroupLayout).toHaveBeenLastCalledWith({ 'workbench-sidebar': 25, 'workbench-editor': 40, 'workbench-chat': 35 })

      // tablet -> desktop -> tablet
      mockIsTablet = false
      rerender(<Layout middle={<EditorProbe />} right={<ChatProbe />} />)
      assertPreserved()
      expect(mockSetGroupLayout).toHaveBeenLastCalledWith({ 'workbench-sidebar': 20, 'workbench-editor': 48, 'workbench-chat': 32 })

      // desktop -> mobile
      mockSetGroupLayout.mockClear()
      mockIsMobile = true; mockActivePanel = 'chat'
      rerender(<Layout middle={<EditorProbe />} right={<ChatProbe />} />)
      assertPreserved()
      expect(screen.getByTestId('bottom-tabs')).toBeInTheDocument()
      expect(mockSetGroupLayout).not.toHaveBeenCalled()
      expect(document.getElementById('chat-panel')).toHaveAttribute('aria-hidden', 'false')
      expect(document.getElementById('editor-panel')).toHaveAttribute('inert')
      await waitFor(() => expect(document.getElementById('files-panel')?.querySelector('.animate-spin')).toBeNull())

      unmount()
      expect(chatUnmount).toHaveBeenCalledTimes(1)
      expect(editorUnmount).toHaveBeenCalledTimes(1)
    })

    it('keeps MobileFileTree lazy and defers chat-on-open until entering mobile mode', async () => {
      mockCurrentProjectId = 'project-desktop-then-mobile'
      requestChatOnOpen('project-desktop-then-mobile')
      const { rerender } = renderWithRouter(<Layout middle={middlePanel} right={rightPanel} />)
      expect(document.getElementById('files-panel')).toBeNull()
      expect(mockSetActivePanel).not.toHaveBeenCalled()

      mockIsMobile = true
      rerender(<Layout middle={middlePanel} right={rightPanel} />)
      expect(mockSetActivePanel).toHaveBeenCalledWith('chat')
      await waitFor(() => expect(document.getElementById('files-panel')?.querySelector('.animate-spin')).toBeNull())
    })
  })
})
