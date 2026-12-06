import { renderHook, act } from '@testing-library/react'
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { useFileSearch } from '../useFileSearch'
import type { FileTreeNode } from '@/types'

const createMockTree = (nodes: Partial<FileTreeNode>[]): FileTreeNode[] =>
  nodes.map((node) => ({
    id: node.id ?? 'test-id',
    title: node.title ?? 'Test Title',
    file_type: node.file_type ?? 'draft',
    parent_id: node.parent_id ?? null,
    order: node.order ?? 0,
    content: node.content ?? '',
    metadata: node.metadata ?? null,
    children: node.children ?? [],
  }))

const advance = (ms = 300) => act(() => { vi.advanceTimersByTime(ms) })

describe('useFileSearch', () => {
  beforeEach(() => { vi.useFakeTimers() })
  afterEach(() => { vi.useRealTimers() })

  describe('debounce, clearing, cleanup & state transitions', () => {
    it.each(['', '   '])('does not search for empty/whitespace query "%s"', (query) => {
      const tree = createMockTree([{ id: '1', title: 'Chapter One' }])
      const { result } = renderHook(() => useFileSearch({ tree, query }))
      expect(result.current).toMatchObject({ results: [], isSearching: false })
      advance(300)
      expect(result.current).toMatchObject({ results: [], isSearching: false })
    })

    it('respects default and custom debounceMs, resets timer on rapid changes, and clears results on empty/whitespace', () => {
      const tree = createMockTree([
        { id: '1', title: 'Chapter One' },
        { id: '2', title: 'Chapter Two' },
        { id: '3', title: 'Introduction', file_type: 'outline' },
      ])
      const custom = renderHook(() => useFileSearch({ tree, query: 'chapter', debounceMs: 500 }))
      expect(custom.result.current).toMatchObject({ results: [], isSearching: true })
      advance(400)
      expect(custom.result.current.results).toEqual([])
      advance(100)
      expect(custom.result.current.results).toHaveLength(2)
      expect(custom.result.current.isSearching).toBe(false)
      custom.unmount()

      const { result, rerender } = renderHook(({ query }) => useFileSearch({ tree, query }), { initialProps: { query: 'Cha' } })
      advance(100)
      rerender({ query: 'Chap' })
      advance(100)
      rerender({ query: 'Chapter' })
      advance(200)
      expect(result.current.results).toEqual([])
      advance(100)
      expect(result.current.results).toHaveLength(2)
      expect(result.current.isSearching).toBe(false)

      // Changing query re-enters isSearching and completes on next debounce.
      rerender({ query: 'Intro' })
      expect(result.current.isSearching).toBe(true)
      advance(300)
      expect(result.current.results).toHaveLength(1)
      expect(result.current.isSearching).toBe(false)

      // Same-query rerender preserves results.
      const prev = result.current.results
      rerender({ query: 'Intro' })
      advance(300)
      expect(result.current.results).toEqual(prev)

      // Clearing or whitespace-only resets immediately.
      rerender({ query: '' })
      expect(result.current).toMatchObject({ results: [], isSearching: false })
      rerender({ query: 'Chapter' })
      expect(result.current.isSearching).toBe(true)
      rerender({ query: '   ' })
      expect(result.current).toMatchObject({ results: [], isSearching: false })
    })

    it('updates results when tree changes', () => {
      const tree1 = createMockTree([{ id: '1', title: 'Chapter One' }])
      const tree2 = createMockTree([{ id: '1', title: 'Chapter One' }, { id: '2', title: 'Chapter Two' }])
      const { result, rerender } = renderHook(({ tree }) => useFileSearch({ tree, query: 'Chapter' }), { initialProps: { tree: tree1 } })
      advance(300)
      expect(result.current.results).toHaveLength(1)
      rerender({ tree: tree2 })
      advance(300)
      expect(result.current.results).toHaveLength(2)
    })

    it('clearSearch cancels pending debounce, stops isSearching, and clears results; unmount clears timeout', () => {
      const clearTimeoutSpy = vi.spyOn(globalThis, 'clearTimeout')
      const tree = createMockTree([{ id: '1', title: 'Chapter One' }])

      const active = renderHook(() => useFileSearch({ tree, query: 'Chapter' }))
      expect(active.result.current.isSearching).toBe(true)
      advance(100)
      act(() => active.result.current.clearSearch())
      expect(active.result.current).toMatchObject({ results: [], isSearching: false })
      advance(200)
      expect(active.result.current.results).toEqual([])
      active.unmount()

      const completed = renderHook(() => useFileSearch({ tree, query: 'Chapter' }))
      advance(300)
      expect(completed.result.current.results).toHaveLength(1)
      act(() => completed.result.current.clearSearch())
      expect(completed.result.current).toMatchObject({ results: [], isSearching: false })
      completed.unmount()

      const unmounted = renderHook(() => useFileSearch({ tree, query: 'Chapter' }))
      advance(100)
      unmounted.unmount()
      expect(clearTimeoutSpy).toHaveBeenCalled()
      advance(200)
      expect(unmounted.result.current.results).toEqual([])
      clearTimeoutSpy.mockRestore()
    })
  })

  describe('matching, ranking & result limits', () => {
    it.each([
      {
        label: 'case-insensitive',
        nodes: [{ id: '1', title: 'CHAPTER ONE' }, { id: '2', title: 'chapter two' }],
        query: 'chapter',
        expectedTitles: ['CHAPTER ONE', 'chapter two'],
      },
      {
        label: 'partial titles',
        nodes: [{ id: '1', title: 'The Great Adventure' }, { id: '2', title: 'Adventure Time' }, { id: '3', title: 'No Match' }],
        query: 'Adventure',
        expectedTitles: ['Adventure Time', 'The Great Adventure'],
      },
      {
        label: 'exact > prefix > contains ranking',
        nodes: [{ id: '3', title: 'The Chapter' }, { id: '2', title: 'Chapter One' }, { id: '1', title: 'Chapter' }],
        query: 'Chapter',
        expectedTitles: ['Chapter', 'Chapter One', 'The Chapter'],
      },
      {
        label: 'alphabetical tie-breaker',
        nodes: [{ id: '1', title: 'Zebra Chapter' }, { id: '2', title: 'Apple Chapter' }, { id: '3', title: 'Mango Chapter' }],
        query: 'Chapter',
        expectedTitles: ['Apple Chapter', 'Mango Chapter', 'Zebra Chapter'],
      },
      {
        label: 'Chinese characters',
        nodes: [{ id: '1', title: '第一章' }, { id: '2', title: '第二章' }, { id: '3', title: 'Chapter One' }],
        query: '章',
        expectedTitles: ['第一章', '第二章'],
      },
      {
        label: 'special regex chars',
        nodes: [{ id: '1', title: 'Chapter [Draft]' }, { id: '2', title: 'Chapter (Final)' }],
        query: '[Draft]',
        expectedTitles: ['Chapter [Draft]'],
      },
      {
        label: 'unicode dashes',
        nodes: [{ id: '1', title: 'Chapter - Test' }, { id: '2', title: 'Chapter \u2014 Em' }, { id: '3', title: 'Chapter \u2013 En' }],
        query: 'Chapter',
        expectedTitles: ['Chapter - Test', 'Chapter \u2013 En', 'Chapter \u2014 Em'],
      },
      {
        label: 'no matches / empty tree / overlong query',
        nodes: [{ id: '1', title: 'Chapter One' }],
        query: 'Chapter'.repeat(50),
        expectedTitles: [],
      },
    ])('handles $label', ({ nodes, query, expectedTitles }) => {
      const { result } = renderHook(() => useFileSearch({ tree: createMockTree(nodes), query }))
      advance(300)
      expect(result.current.results.map((r) => r.title)).toEqual(expectedTitles)
    })

    it('limits results by custom maxResults (keeping top-scored) and defaults to 50', () => {
      const rankedTree = createMockTree([
        { id: '1', title: 'Chapter' }, { id: '2', title: 'Chapter One' },
        { id: '3', title: 'The Chapter' }, { id: '4', title: 'Another Chapter' },
      ])
      const limited = renderHook(() => useFileSearch({ tree: rankedTree, query: 'Chapter', maxResults: 2 }))
      advance(300)
      expect(limited.result.current.results).toHaveLength(2)
      expect(limited.result.current.results[0].id).toBe('1')

      const many = createMockTree(Array.from({ length: 75 }, (_, i) => ({ id: `f-${i}`, title: `Chapter ${i}` })))
      const def = renderHook(() => useFileSearch({ tree: many, query: 'Chapter' }))
      advance(300)
      expect(def.result.current.results).toHaveLength(50)
    })
  })

  describe('hierarchy, result format & edge cases', () => {
    it('builds parentPath across nested folders, preserves all file types, and formats result fields', () => {
      const nested = createMockTree([
        {
          id: '1', title: 'Book', file_type: 'folder',
          children: [{
            id: '2', title: 'Part One', file_type: 'folder', parent_id: '1',
            children: [{ id: '3', title: 'Chapter One', file_type: 'draft', parent_id: '2' } as FileTreeNode],
          } as FileTreeNode],
        },
        { id: '4', title: 'Story Outline', file_type: 'outline', parent_id: 'root-p' },
        { id: '5', title: 'Story Draft', file_type: 'draft', parent_id: null },
      ])
      const ch = renderHook(() => useFileSearch({ tree: nested, query: 'Chapter' }))
      advance(300)
      expect(ch.result.current.results[0]).toMatchObject({ id: '3', title: 'Chapter One', fileType: 'draft', parentPath: 'Book > Part One', parentId: '2' })

      const st = renderHook(() => useFileSearch({ tree: nested, query: 'Story' }))
      advance(300)
      expect(st.result.current.results.map((r) => r.fileType).sort()).toEqual(['draft', 'outline'])
      expect(st.result.current.results.find((r) => r.id === '5')?.parentPath).toBe('')
      expect(st.result.current.results.find((r) => r.id === '4')?.parentId).toBe('root-p')
    })

    it('handles empty tree, deeply nested 5-level tree, blank titles, and null children gracefully', () => {
      let node: FileTreeNode = createMockTree([{ id: 'leaf', title: 'Leaf Chapter' }])[0]!
      for (let i = 5; i >= 1; i--) {
        node = { ...createMockTree([{ id: `level-${i}`, title: `Level ${i}`, file_type: 'folder', parent_id: i > 1 ? `level-${i - 1}` : null }])[0]!, children: [node] }
      }
      const deep = renderHook(() => useFileSearch({ tree: [node], query: 'Leaf' }))
      advance(300)
      expect(deep.result.current.results[0]).toMatchObject({ title: 'Leaf Chapter' })
      expect(deep.result.current.results[0].parentPath).toContain('Level 1 > Level 2')

      const edge = createMockTree([
        { id: '1', title: '' },
        { id: '2', title: 'Valid Parent', file_type: 'folder', children: null as unknown as FileTreeNode[] },
      ])
      const res = renderHook(() => useFileSearch({ tree: edge, query: 'Valid' }))
      advance(300)
      expect(res.result.current.results).toHaveLength(1)

      const emptyTree: FileTreeNode[] = []
      const empty = renderHook(() => useFileSearch({ tree: emptyTree, query: 'Anything' }))
      advance(300)
      expect(empty.result.current).toMatchObject({ results: [], isSearching: false })
    })
  })
})
