import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { render, screen, waitFor, act } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { ThinkingContent } from '../ThinkingContent'

vi.mock('../LazyMarkdown', async () => {
  const ReactMarkdown = (await import('react-markdown')).default
  const remarkGfm = (await import('remark-gfm')).default

  const SyncMarkdown = ({
    children,
    className,
  }: {
    children: string
    className?: string
  }) => (
    <div className={className}>
      <ReactMarkdown remarkPlugins={[remarkGfm]}>{children}</ReactMarkdown>
    </div>
  )

  return {
    LazyMarkdown: SyncMarkdown,
    default: SyncMarkdown,
  }
})

const thinkingLabels: Record<string, string> = {
  'chat:tool.edit_file': '编辑文件',
  'chat:workflow.agents.writer': '内容创作者',
  'chat:thinking.reasoningInProgress': 'Reasoning through your request…',
}

const mockUiLanguage = vi.hoisted(() => ({ value: 'zh' }))

vi.mock('react-i18next', () => ({
  useTranslation: () => ({
    t: (key: string) => thinkingLabels[key] ?? key,
    i18n: { language: mockUiLanguage.value },
  }),
}))

const EXPANDED_KEY = 'zenstory_thinking_expanded_v2'
const LEGACY_EXPANDED_KEY = 'zenstory_thinking_expanded'

describe('ThinkingContent', () => {
  beforeEach(() => {
    // Clear localStorage completely before each test
    localStorage.clear()
    mockUiLanguage.value = 'zh'
    // Reset mocks
    vi.clearAllMocks()
  })

  afterEach(() => {
    // Clean up localStorage after each test
    localStorage.clear()
  })

  it('returns null when content is only whitespace', () => {
    // Use template literal with explicit whitespace characters
    const whitespaceContent = '   \n\t  '
    const { container } = render(<ThinkingContent content={whitespaceContent} />)
    expect(container.firstChild).toBeNull()
  })

  it('renders thinking text', async () => {
    // Set to expanded state
    localStorage.setItem(EXPANDED_KEY, 'true')

    render(<ThinkingContent content="Analyzing your request..." />)
    expect(screen.getByText('chat:thinking.title')).toBeInTheDocument()
    expect(screen.getByText('Analyzing your request...')).toBeInTheDocument()
  })

  it('returns null when content is empty', () => {
    const { container } = render(<ThinkingContent content="" />)
    expect(container.firstChild).toBeNull()
  })

  it('toggles visibility when clicked', async () => {
    const user = userEvent.setup()
    // Start expanded
    localStorage.setItem(EXPANDED_KEY, 'true')

    render(<ThinkingContent content="Thinking process" />)

    const button = screen.getByRole('button')
    // Content should be visible initially
    expect(screen.getByText('Thinking process')).toBeInTheDocument()

    // Click to collapse
    await act(async () => {
      await user.click(button)
    })

    await waitFor(() => {
      expect(screen.queryByText('Thinking process')).not.toBeInTheDocument()
    })

    // Click to expand again
    await act(async () => {
      await user.click(button)
    })

    await waitFor(() => {
      expect(screen.getByText('Thinking process')).toBeInTheDocument()
    })
  })

  it('is collapsed by default for a new author, shows a live rolling preview while streaming, and does not write storage on mount', () => {
    const { container } = render(<ThinkingContent content="First sentence. Latest thinking step" isStreaming />)

    // Still collapsed by default: full prose panel is not expanded.
    expect(container.querySelector('.prose')).not.toBeInTheDocument()
    // The title, streaming dots, and single-line collapsed preview stay visible while streaming.
    expect(screen.getByText('chat:thinking.title')).toBeInTheDocument()
    const preview = screen.getByTestId('thinking-live-preview')
    expect(preview).toHaveTextContent('Latest thinking step')
    expect(preview.className).toContain('truncate')
    expect(preview.className).toContain('min-w-0')
    expect(screen.getByRole('button')).toHaveAttribute('aria-expanded', 'false')
    expect(screen.getByRole('button').className).not.toContain('-ml-1.5')
    expect(screen.getByRole('button').className).toContain('focus-visible:ring-inset')
    expect(screen.getByRole('button').querySelectorAll('.animate-pulse')).toHaveLength(3)
    expect(localStorage.getItem(EXPANDED_KEY)).toBeNull()
  })

  it('updates the collapsed preview as reasoning streams and reverts to clean header when streaming finishes', () => {
    const { rerender } = render(
      <ThinkingContent
        content={'### 分析\n1. 先读大纲。\n2. 正在核对 **林舟** 的出场线索，并用 edit_file 准备修改'}
        isStreaming
      />,
    )

    // Latest non-empty line with markdown stripped and internal tool names sanitized.
    expect(screen.getByTestId('thinking-live-preview')).toHaveTextContent('正在核对 林舟 的出场线索，并用 编辑文件 准备修改')

    // Rolls forward to the newest clause when a single sentence grows long.
    rerender(
      <ThinkingContent
        content="首先我需要确认林舟在第一章的动机，其次检查苏晚的出场时间，但私下里却在秘密联络边关旧部，接下来我要检查第二章里这段伏笔有没有回收"
        isStreaming
      />,
    )
    expect(screen.getByTestId('thinking-live-preview')).toHaveTextContent('接下来我要检查第二章里这段伏笔有没有回收')

    // Once streaming finishes, preview and pulsing dots disappear, reverting to the quiet collapsed header.
    rerender(
      <ThinkingContent
        content="首先我需要确认林舟在第一章的动机，接下来我要检查第二章里这段伏笔有没有回收"
        isStreaming={false}
      />,
    )
    expect(screen.queryByTestId('thinking-live-preview')).not.toBeInTheDocument()
    expect(screen.getByRole('button').querySelectorAll('.animate-pulse')).toHaveLength(0)
    expect(screen.getByText('chat:thinking.title')).toBeInTheDocument()
  })

  it('expands cleanly on click while streaming, hiding the header preview while open', async () => {
    const user = userEvent.setup()
    render(<ThinkingContent content={'第一句。\n第二句正在推演中'} isStreaming />)

    expect(screen.getByTestId('thinking-live-preview')).toHaveTextContent('第二句正在推演中')

    const button = screen.getByRole('button')
    await act(async () => {
      await user.click(button)
    })

    expect(button).toHaveAttribute('aria-expanded', 'true')
    expect(screen.queryByTestId('thinking-live-preview')).not.toBeInTheDocument()
    expect(screen.getByText(/第一句/)).toBeInTheDocument()
    expect(screen.getByText(/第二句正在推演中/)).toBeInTheDocument()

    // Collapsing back while still streaming restores the live preview cleanly.
    await act(async () => {
      await user.click(button)
    })
    await waitFor(() => {
      expect(button).toHaveAttribute('aria-expanded', 'false')
      expect(screen.getByTestId('thinking-live-preview')).toHaveTextContent('第二句正在推演中')
    })
  })

  it('falls back cleanly without a preview span when streaming content has only punctuation or code fences', () => {
    render(<ThinkingContent content={'```\n---\n...'} isStreaming />)

    expect(screen.getByText('chat:thinking.title')).toBeInTheDocument()
    expect(screen.queryByTestId('thinking-live-preview')).not.toBeInTheDocument()
    expect(screen.getByRole('button').querySelectorAll('.animate-pulse')).toHaveLength(3)
  })

  it('ignores the legacy key that the old panel wrote as "true" on every mount', () => {
    localStorage.setItem(LEGACY_EXPANDED_KEY, 'true')

    render(<ThinkingContent content="Thinking process" />)

    expect(screen.queryByText('Thinking process')).not.toBeInTheDocument()
    expect(localStorage.getItem(EXPANDED_KEY)).toBeNull()
  })

  it('collapses when the stored choice is false', async () => {
    localStorage.setItem(EXPANDED_KEY, 'false')

    render(<ThinkingContent content="Thinking process" />)

    expect(screen.queryByText('Thinking process')).not.toBeInTheDocument()
  })

  it('expands when the author previously chose to expand', () => {
    localStorage.setItem(EXPANDED_KEY, 'true')

    render(<ThinkingContent content="Thinking process" />)

    expect(screen.getByText('Thinking process')).toBeInTheDocument()
  })

  it('persists the choice only after the author toggles', async () => {
    const user = userEvent.setup()

    render(<ThinkingContent content="Thinking process" />)
    expect(localStorage.getItem(EXPANDED_KEY)).toBeNull()

    await act(async () => {
      await user.click(screen.getByRole('button'))
    })
    expect(screen.getByText('Thinking process')).toBeInTheDocument()
    expect(localStorage.getItem(EXPANDED_KEY)).toBe('true')

    await act(async () => {
      await user.click(screen.getByRole('button'))
    })
    await waitFor(() => {
      expect(localStorage.getItem(EXPANDED_KEY)).toBe('false')
    })
  })

  it('shows a cleaned copy of the reasoning without internal names, ids or markers', () => {
    localStorage.setItem(EXPANDED_KEY, 'true')
    const raw = [
      '用 edit_file 改 3f2b1c9e-8a7d-4e6f-9b0a-1c2d3e4f5a6b，然后交给 `writer` [TASK_COMPLETE]',
      '<file id="draft-1" title="第一章">',
    ].join('\n')

    const { container } = render(<ThinkingContent content={raw} />)

    expect(screen.getByText('用 编辑文件 改 …，然后交给 内容创作者')).toBeInTheDocument()
    expect(container.textContent).not.toMatch(/edit_file|3f2b1c9e|TASK_COMPLETE|<file|`writer`/)
  })

  it('renders nothing when only internal markup is left after cleaning', () => {
    const { container } = render(<ThinkingContent content={'<file id="a">\n[TASK_COMPLETE]'} />)
    expect(container.firstChild).toBeNull()
  })

  it('shows streaming dots when isStreaming is true', () => {
    localStorage.setItem(EXPANDED_KEY, 'true')
    render(<ThinkingContent content="Thinking..." isStreaming={true} />)

    // Animated dots should be present
    const container = screen.getByText('chat:thinking.title').parentElement
    const dots = container?.querySelectorAll('.animate-pulse')
    expect(dots?.length || 0).toBeGreaterThan(0)
  })

  it('does not show streaming dots when isStreaming is false', () => {
    localStorage.setItem(EXPANDED_KEY, 'true')
    render(<ThinkingContent content="Thinking..." isStreaming={false} />)

    // No animated dots in the button area
    const titleElement = screen.getByText('chat:thinking.title')
    const container = titleElement.parentElement
    const dots = container?.querySelectorAll('.animate-pulse')
    expect(dots?.length || 0).toBe(0)
  })

  it('renders markdown content', async () => {
    localStorage.setItem(EXPANDED_KEY, 'true')
    const content = `# Analysis

- Point 1
- Point 2`
    render(<ThinkingContent content={content} />)

    // Content should be visible
    expect(screen.getByRole('heading', { name: 'Analysis' })).toBeInTheDocument()
    expect(screen.getByText('Point 1')).toBeInTheDocument()
    expect(screen.getByText('Point 2')).toBeInTheDocument()
  })

  it('renders bold markdown text', async () => {
    localStorage.setItem(EXPANDED_KEY, 'true')
    render(<ThinkingContent content="This is **important** thinking" />)

    const strongElement = screen.getByText('important')
    expect(strongElement.tagName).toBe('STRONG')
  })

  it('renders italic markdown text', async () => {
    localStorage.setItem(EXPANDED_KEY, 'true')
    render(<ThinkingContent content="This is *emphasized* thinking" />)

    const emElement = screen.getByText('emphasized')
    expect(emElement.tagName).toBe('EM')
  })

  it('renders code blocks in markdown', async () => {
    localStorage.setItem(EXPANDED_KEY, 'true')
    render(<ThinkingContent content="Use `code` here" />)

    const codeElement = screen.getByText('code')
    expect(codeElement.tagName).toBe('CODE')
  })

  it('renders links in markdown', async () => {
    localStorage.setItem(EXPANDED_KEY, 'true')
    render(<ThinkingContent content="See [docs](https://example.com)" />)

    const link = screen.getByRole('link', { name: 'docs' })
    expect(link).toHaveAttribute('href', 'https://example.com')
  })

  it('renders lists in markdown', async () => {
    localStorage.setItem(EXPANDED_KEY, 'true')
    const content = `- Item 1
- Item 2
- Item 3`
    render(<ThinkingContent content={content} />)

    expect(screen.getByText('Item 1')).toBeInTheDocument()
    expect(screen.getByText('Item 2')).toBeInTheDocument()
    expect(screen.getByText('Item 3')).toBeInTheDocument()
  })

  it('has correct aria-label for expand button', async () => {
    // Start collapsed
    localStorage.setItem(EXPANDED_KEY, 'false')
    render(<ThinkingContent content="Thinking process" />)

    const button = screen.getByRole('button')
    // When collapsed, aria-label should be 'expand'
    expect(button).toHaveAttribute('aria-label', 'chat:thinking.expand')
  })

  it('has correct aria-label for collapse button', () => {
    // Start expanded
    localStorage.setItem(EXPANDED_KEY, 'true')
    render(<ThinkingContent content="Thinking process" />)

    const button = screen.getByRole('button')
    // When expanded, aria-label should be 'collapse'
    expect(button).toHaveAttribute('aria-label', 'chat:thinking.collapse')
  })

  it('handles long content', async () => {
    localStorage.setItem(EXPANDED_KEY, 'true')
    const longContent = 'A'.repeat(1000)
    render(<ThinkingContent content={longContent} />)

    // The content should be displayed (may be broken up by markdown rendering)
    const contentArea = screen.getByText(/A+/)
    expect(contentArea).toBeInTheDocument()
  })

  it('handles multiline content', async () => {
    localStorage.setItem(EXPANDED_KEY, 'true')
    const multilineContent = `Line 1
Line 2
Line 3`
    render(<ThinkingContent content={multilineContent} />)

    // Check for at least one line
    expect(screen.getByText(/Line 1/)).toBeInTheDocument()
  })

  it('rotates chevron icon upward when expanded', () => {
    localStorage.setItem(EXPANDED_KEY, 'true')
    render(<ThinkingContent content="Thinking" />)

    // Single rotating chevron rotates 180deg when expanded
    const button = screen.getByRole('button')
    const chevron = button.querySelector('svg')
    expect(chevron).toBeInTheDocument()
    expect(chevron?.getAttribute('class')).toContain('motion-chevron')
    expect(chevron?.getAttribute('class')).toContain('rotate-180')
  })

  it('replaces CJK-heavy collapsed livePreview with a localized status line on non-zh UI while still showing full reasoning when expanded', async () => {
    const user = userEvent.setup()
    mockUiLanguage.value = 'en'

    render(<ThinkingContent content="我先检查一下第一章的大纲和人物关系。" isStreaming />)

    expect(screen.getByTestId('thinking-live-preview')).toHaveTextContent('Reasoning through your request…')
    expect(screen.getByTestId('thinking-live-preview').textContent).not.toMatch(/检查一下/)

    // Expanding the drawer still reveals the full sanitized reasoning if the author clicks.
    await act(async () => {
      await user.click(screen.getByRole('button'))
    })
    expect(screen.getByText(/我先检查一下第一章的大纲和人物关系/)).toBeInTheDocument()
  })

  it('keeps normal English collapsed livePreview on non-zh UI', () => {
    mockUiLanguage.value = 'en'
    render(<ThinkingContent content="Checking chapter 1 pacing and dialogue beats" isStreaming />)
    expect(screen.getByTestId('thinking-live-preview')).toHaveTextContent('Checking chapter 1 pacing and dialogue beats')
  })

  it('preserves Japanese livePreview with Kana on ja UI while still suppressing pure Chinese preview', () => {
    mockUiLanguage.value = 'ja'
    const { rerender } = render(
      <ThinkingContent content="第1章の構成とキャラクター設定を確認しています" isStreaming />,
    )
    expect(screen.getByTestId('thinking-live-preview')).toHaveTextContent(
      '第1章の構成とキャラクター設定を確認しています',
    )

    rerender(<ThinkingContent content="我先检查一下第一章的大纲和人物关系。" isStreaming />)
    expect(screen.getByTestId('thinking-live-preview')).toHaveTextContent('Reasoning through your request…')
    expect(screen.getByTestId('thinking-live-preview').textContent).not.toMatch(/检查一下/)
  })

  it('shows chevron icon pointing down when collapsed', async () => {
    localStorage.setItem(EXPANDED_KEY, 'false')
    render(<ThinkingContent content="Thinking" />)

    const button = screen.getByRole('button')
    const chevron = button.querySelector('svg')
    expect(chevron).toBeInTheDocument()
    expect(chevron?.getAttribute('class')).toContain('motion-chevron')
    expect(chevron?.getAttribute('class')).not.toContain('rotate-180')
  })
})
