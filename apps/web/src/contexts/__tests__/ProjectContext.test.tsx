import { render, renderHook, act, waitFor, screen } from '@testing-library/react'
import { useEffect, type ReactNode } from 'react'
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import { ProjectProvider, useProject } from '../ProjectContext'
import type { Project, SelectedItem } from '../../types'
import { createAuthValue } from '../../test/mocks'

vi.mock('../../lib/api', () => ({
  projectApi: {
    getAll: vi.fn(), get: vi.fn(), create: vi.fn(), update: vi.fn(), delete: vi.fn(), patch: vi.fn(), getTemplates: vi.fn(),
  },
}))

vi.mock('../AuthContext', () => ({ useAuth: vi.fn() }))

vi.mock('diff-match-patch', () => ({
  diff_match_patch: vi.fn().mockImplementation(function () {
    return { diff_main: vi.fn().mockReturnValue([[0, 'same'], [1, 'added']]), diff_cleanupSemantic: vi.fn() }
  }),
  DIFF_DELETE: -1, DIFF_INSERT: 1, DIFF_EQUAL: 0,
}))

import { projectApi } from '../../lib/api'
import i18n from '../../lib/i18n'
import { useAuth } from '../AuthContext'

vi.spyOn(console, 'log').mockImplementation(() => {})
vi.spyOn(console, 'warn').mockImplementation(() => {})
vi.spyOn(console, 'error').mockImplementation(() => {})

const mockUser = {
  id: 'user-123', username: 'testuser', email: 'test@example.com', email_verified: true,
  is_active: true, is_superuser: false, created_at: '2024-01-01T00:00:00Z', updated_at: '2024-01-01T00:00:00Z',
}

const mockProjects: Project[] = [
  { id: 'project-1', name: 'Project 1', description: 'First project', project_type: 'novel', created_at: '2024-01-01T00:00:00Z', updated_at: '2024-01-02T00:00:00Z' },
  { id: 'project-2', name: 'Project 2', description: 'Second project', project_type: 'short', created_at: '2024-01-01T00:00:00Z', updated_at: '2024-01-03T00:00:00Z' },
]

const wrapper = ({ children }: { children: ReactNode }) => <ProjectProvider>{children}</ProjectProvider>

function mockAuthUser(user: typeof mockUser | null) {
  vi.mocked(useAuth).mockReturnValue(createAuthValue({ user }) as ReturnType<typeof useAuth>)
}

async function mountLoaded(projects: Project[] = mockProjects, user: typeof mockUser | null = mockUser) {
  vi.mocked(projectApi.getAll).mockResolvedValue(projects)
  mockAuthUser(user)
  const rendered = renderHook(() => useProject(), { wrapper })
  if (user) await waitFor(() => expect(rendered.result.current.loading).toBe(false))
  return rendered
}

describe('ProjectContext', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    localStorage.clear()
  })

  afterEach(() => {
    vi.clearAllTimers()
  })

  describe('selection, persistence, loading & account switches', () => {
    it('initializes empty when unauthenticated and starts loading=true while pending for authenticated user', () => {
      mockAuthUser(null)
      const unauth = renderHook(() => useProject(), { wrapper })
      expect(unauth.result.current).toMatchObject({ projects: [], currentProject: null, currentProjectId: null, loading: false })
      unauth.unmount()

      vi.mocked(projectApi.getAll).mockImplementation(() => new Promise(() => {}))
      mockAuthUser(mockUser)
      const loading = renderHook(() => useProject(), { wrapper })
      expect(loading.result.current.loading).toBe(true)
    })

    it('loads projects, selects most recently updated, restores valid localStorage id, and falls back on missing id or empty list', async () => {
      let mounted = await mountLoaded()
      expect(mounted.result.current.projects).toEqual(mockProjects)
      expect(mounted.result.current.currentProjectId).toBe('project-2')
      expect(mounted.result.current.currentProject?.name).toBe('Project 2')
      mounted.unmount()

      localStorage.setItem('zenstory_current_project_id:user-123', 'project-1')
      mounted = await mountLoaded()
      expect(mounted.result.current.currentProjectId).toBe('project-1')
      mounted.unmount()

      localStorage.setItem('zenstory_current_project_id:user-123', 'non-existent-id')
      mounted = await mountLoaded()
      expect(mounted.result.current.currentProjectId).toBe('project-2')
      mounted.unmount()

      mounted = await mountLoaded([])
      expect(mounted.result.current.projects).toEqual([])
      expect(mounted.result.current.currentProjectId).toBeNull()
    })

    it('clears project state on logout and ignores stale A getAll / update / delete completions after account switch', async () => {
      let resolveA!: (projects: Project[]) => void
      let resolveB!: (projects: Project[]) => void
      vi.mocked(projectApi.getAll)
        .mockReturnValueOnce(new Promise((r) => { resolveA = r }))
        .mockReturnValueOnce(new Promise((r) => { resolveB = r }))
      mockAuthUser(mockUser)
      const { result, rerender, unmount } = renderHook(() => useProject(), { wrapper })

      const userB = { ...mockUser, id: 'user-b', username: 'user-b' }
      mockAuthUser(userB)
      rerender()
      expect(result.current.projects).toEqual([])
      expect(result.current.loading).toBe(true)

      resolveB([{ ...mockProjects[1]!, id: 'project-b', name: 'Project B' }])
      await waitFor(() => expect(result.current.projects.map((p) => p.id)).toEqual(['project-b']))

      resolveA([{ ...mockProjects[0]!, id: 'project-a', name: 'Project A' }])
      await act(async () => Promise.resolve())
      expect(result.current.projects.map((p) => p.id)).toEqual(['project-b'])
      expect(result.current.currentProject?.id).toBe('project-b')
      expect(result.current.error).toBeNull()
      expect(result.current.loading).toBe(false)

      mockAuthUser(null)
      rerender()
      expect(result.current.projects).toEqual([])
      expect(result.current.currentProjectId).toBeNull()
      unmount()

      // Stale in-flight update/delete from account A must not mutate account B.
      let resolveUpdate!: (project: Project) => void
      let resolveDelete!: () => void
      vi.mocked(projectApi.getAll)
        .mockResolvedValueOnce(mockProjects)
        .mockResolvedValueOnce([{ ...mockProjects[0]!, id: 'project-b', name: 'Project B' }])
      vi.mocked(projectApi.update).mockReturnValueOnce(new Promise((r) => { resolveUpdate = r }))
      vi.mocked(projectApi.delete).mockReturnValueOnce(new Promise((r) => { resolveDelete = r }))
      mockAuthUser(mockUser)
      const second = renderHook(() => useProject(), { wrapper })
      await waitFor(() => expect(second.result.current.projects).toHaveLength(2))

      let updatePromise!: Promise<Project>
      let deletePromise!: Promise<void>
      act(() => {
        updatePromise = second.result.current.updateProject('project-b', { name: 'Mutated by A' })
        deletePromise = second.result.current.deleteProject('project-b')
      })
      mockAuthUser(userB)
      second.rerender()
      await waitFor(() => expect(second.result.current.projects.map((p) => p.id)).toEqual(['project-b']))

      await act(async () => {
        resolveUpdate({ ...mockProjects[0]!, id: 'project-b', name: 'Mutated by A' })
        resolveDelete()
        await Promise.all([updatePromise, deletePromise])
      })
      expect(second.result.current.projects.map((p) => p.name)).toEqual(['Project B'])
      expect(second.result.current.currentProjectId).toBe('project-b')
    })

    it('setCurrentProjectId & switchProject manage selectedItem, localStorage, and non-existent ids', async () => {
      const { result } = await mountLoaded()
      const item: SelectedItem = { id: 'file-1', type: 'draft', title: 'Chapter 1' }

      act(() => result.current.setSelectedItem(item))
      expect(result.current.selectedItem).toEqual(item)

      // Re-selecting current project preserves selectedItem.
      act(() => result.current.setCurrentProjectId('project-2'))
      expect(result.current.selectedItem).toEqual(item)

      // Switching to another existing project clears selectedItem and updates localStorage.
      act(() => result.current.switchProject('project-1'))
      expect(result.current.currentProjectId).toBe('project-1')
      expect(result.current.selectedItem).toBeNull()
      expect(localStorage.getItem('zenstory_current_project_id:user-123')).toBe('project-1')

      // switchProject ignores non-existent ids.
      act(() => result.current.switchProject('non-existent'))
      expect(result.current.currentProjectId).toBe('project-1')

      // Direct setCurrentProjectId to unknown id derives currentProject=null; setting null clears storage.
      act(() => result.current.setCurrentProjectId('non-existent'))
      expect(result.current.currentProject).toBeNull()
      act(() => result.current.setCurrentProjectId(null))
      expect(localStorage.getItem('zenstory_current_project_id:user-123')).toBeNull()
    })

    it('preserves SWR-hydrated selection and keeps callbacks stable across same-user /me object refresh', async () => {
      vi.mocked(projectApi.getAll).mockResolvedValue(mockProjects)
      mockAuthUser(mockUser)

      function SwrRouteChild() {
        const { projects, currentProjectId, selectedItem, setCurrentProjectId, hydrateProject, setSelectedItem } = useProject()
        useEffect(() => {
          setCurrentProjectId('project-1')
          hydrateProject(mockProjects[0]!)
          setSelectedItem({ id: 'file-a', title: 'Chapter A', type: 'draft' })
        }, [hydrateProject, setCurrentProjectId, setSelectedItem])
        useEffect(() => { setCurrentProjectId('project-1') }, [projects, setCurrentProjectId])
        return <div data-testid="swr-child" data-project={currentProjectId ?? ''} data-selected={selectedItem?.id ?? ''} />
      }

      const { unmount } = render(<ProjectProvider><SwrRouteChild /></ProjectProvider>)
      await waitFor(() => {
        expect(projectApi.getAll).toHaveBeenCalledTimes(1)
        const probe = screen.getByTestId('swr-child')
        expect(probe).toHaveAttribute('data-project', 'project-1')
        expect(probe).toHaveAttribute('data-selected', 'file-a')
      })
      unmount()

      vi.mocked(projectApi.getAll).mockClear()
      const authBase = createAuthValue()
      vi.mocked(useAuth).mockReturnValue({ ...authBase, user: mockUser } as ReturnType<typeof useAuth>)
      const { result, rerender } = renderHook(() => useProject(), { wrapper })
      await waitFor(() => expect(result.current.projects).toHaveLength(2))

      const initSet = result.current.setCurrentProjectId
      const initRefresh = result.current.refreshProjects
      vi.mocked(useAuth).mockReturnValue({ ...authBase, user: { ...mockUser, updated_at: '2026-11-27T12:00:00Z' } } as ReturnType<typeof useAuth>)
      rerender()

      expect(result.current.setCurrentProjectId).toBe(initSet)
      expect(result.current.refreshProjects).toBe(initRefresh)
      expect(projectApi.getAll).toHaveBeenCalledTimes(1)
      act(() => result.current.setCurrentProjectId('project-1'))
      expect(localStorage.getItem('zenstory_current_project_id:user-123')).toBe('project-1')
    })
  })

  describe('CRUD, refresh & error handling', () => {
    it('creates, updates, deletes, and refreshes projects', async () => {
      const newProject: Project = {
        id: 'project-new', name: 'New Project', description: 'A new project', project_type: 'novel',
        created_at: '2024-01-04T00:00:00Z', updated_at: '2024-01-04T00:00:00Z',
      }
      const updatedProject: Project = { ...mockProjects[0]!, name: 'Updated Project 1', description: 'Updated description' }
      vi.mocked(projectApi.create).mockResolvedValueOnce(newProject)
      vi.mocked(projectApi.update).mockResolvedValueOnce(updatedProject)
      vi.mocked(projectApi.delete).mockResolvedValue(undefined)

      const { result } = await mountLoaded()

      let created: Project | undefined
      await act(async () => { created = await result.current.createProject('New Project', 'A new project', 'novel') })
      expect(projectApi.create).toHaveBeenCalledWith({ name: 'New Project', description: 'A new project', project_type: 'novel' })
      expect(created).toEqual(newProject)

      let updated: Project | undefined
      await act(async () => { updated = await result.current.updateProject('project-1', { name: 'Updated Project 1', description: 'Updated description' }) })
      expect(projectApi.update).toHaveBeenCalledWith('project-1', { name: 'Updated Project 1', description: 'Updated description' })
      expect(updated).toEqual(updatedProject)
      expect(result.current.projects.find((p) => p.id === 'project-1')?.name).toBe('Updated Project 1')

      await act(async () => { await result.current.deleteProject('project-1') })
      expect(projectApi.delete).toHaveBeenCalledWith('project-1')

      const callsBefore = vi.mocked(projectApi.getAll).mock.calls.length
      await act(async () => { await result.current.refreshProjects() })
      expect(vi.mocked(projectApi.getAll).mock.calls.length).toBe(callsBefore + 1)
    })

    it('refreshProject updates one project in place without flipping loading and ignores errors/unlisted ids', async () => {
      vi.mocked(projectApi.getAll).mockResolvedValue(mockProjects)
      mockAuthUser(mockUser)
      const loadingHistory: boolean[] = []
      const { result } = renderHook(() => {
        const ctx = useProject()
        loadingHistory.push(ctx.loading)
        return ctx
      }, { wrapper })
      await waitFor(() => { expect(result.current.projects).toHaveLength(2); expect(result.current.loading).toBe(false) })
      const getAllCalls = vi.mocked(projectApi.getAll).mock.calls.length
      const currentBefore = result.current.currentProjectId
      loadingHistory.length = 0

      vi.mocked(projectApi.get).mockResolvedValueOnce({ ...mockProjects[1]!, name: '雾港来信' })
      await act(async () => { await result.current.refreshProject('project-2') })
      expect(projectApi.get).toHaveBeenCalledWith('project-2')
      expect(vi.mocked(projectApi.getAll).mock.calls.length).toBe(getAllCalls)
      expect(result.current.projects.find((p) => p.id === 'project-2')?.name).toBe('雾港来信')
      expect(result.current.currentProjectId).toBe(currentBefore)
      expect(loadingHistory).not.toContain(true)

      const before = result.current.projects
      vi.mocked(projectApi.get).mockRejectedValueOnce(new Error('network'))
      await act(async () => { await result.current.refreshProject('project-1') })
      vi.mocked(projectApi.get).mockResolvedValueOnce({ ...mockProjects[0]!, id: 'project-9', name: 'Other' })
      await act(async () => { await result.current.refreshProject('project-9') })
      expect(result.current.projects).toEqual(before)
      expect(result.current.loading).toBe(false)
    })

    it('filters invalid projects, handles load errors, and propagates create/update/delete errors', async () => {
      const invalid = [null, undefined, { id: '', name: 'Empty' }, { id: 'valid-1', name: 'V1' }, { id: 'valid-2', name: 'V2' }, { id: 123, name: 'Num' }] as unknown as Project[]
      let mounted = await mountLoaded(invalid)
      expect(mounted.result.current.projects.map((p) => p.id)).toEqual(['valid-1', 'valid-2'])
      mounted.unmount()

      for (const [thrown, expectedMsg] of [
        [new Error('Network error'), 'Network error'],
        ['string error', i18n.t('errors:ERR_INTERNAL_SERVER_ERROR')],
      ] as const) {
        vi.mocked(projectApi.getAll).mockRejectedValueOnce(thrown)
        mockAuthUser(mockUser)
        const errHook = renderHook(() => useProject(), { wrapper })
        await waitFor(() => expect(errHook.result.current.loading).toBe(false))
        expect(errHook.result.current.error).toBe(expectedMsg)
        errHook.unmount()
      }

      mounted = await mountLoaded()
      vi.mocked(projectApi.create).mockResolvedValueOnce({} as Project)
      await expect(mounted.result.current.createProject('T', 'd')).rejects.toThrow('Invalid project data returned from server')
      vi.mocked(projectApi.create).mockRejectedValueOnce(new Error('Create failed'))
      await expect(mounted.result.current.createProject('T', 'd')).rejects.toThrow('Create failed')
      vi.mocked(projectApi.update).mockRejectedValueOnce(new Error('Update failed'))
      await expect(mounted.result.current.updateProject('project-1', { name: 'N' })).rejects.toThrow('Update failed')
      vi.mocked(projectApi.delete).mockRejectedValueOnce(new Error('Delete failed'))
      await expect(mounted.result.current.deleteProject('project-1')).rejects.toThrow('Delete failed')
    })

    it('throws when useProject is called outside ProjectProvider', () => {
      expect(() => renderHook(() => useProject())).toThrow('useProject must be used within a ProjectProvider')
    })
  })

  describe('tree/editor refresh, streaming, diff review & agent UI action queue', () => {
    it('tracks file tree refresh, editor refresh, and streaming lifecycle (auto-start, ignore other file, finish)', async () => {
      const { result } = await mountLoaded()

      act(() => {
        result.current.triggerFileTreeRefresh()
        result.current.triggerFileTreeRefresh()
        result.current.triggerFileTreeRefresh()
      })
      expect(result.current.fileTreeVersion).toBe(3)

      expect(result.current.lastEditedFileId).toBeNull()
      act(() => result.current.triggerEditorRefresh('file-1'))
      expect(result.current.lastEditedFileId).toBe('file-1')
      expect(result.current.editorRefreshVersion).toBe(1)
      act(() => result.current.triggerEditorRefresh('file-2'))
      expect(result.current.lastEditedFileId).toBe('file-2')
      expect(result.current.editorRefreshVersion).toBe(2)

      // Auto-start + append + same-file startFileStreaming does not reset + ignore other file + finish.
      act(() => result.current.appendFileContent('file-1', 'Hello '))
      expect(result.current.streamingFileId).toBe('file-1')
      await waitFor(() => expect(result.current.streamingContent).toBe('Hello '))

      act(() => {
        result.current.startFileStreaming('file-1')
        result.current.appendFileContent('file-1', 'World')
        result.current.appendFileContent('file-2', 'Ignored')
        result.current.finishFileStreaming('file-2')
      })
      expect(result.current.streamingFileId).toBe('file-1')
      await waitFor(() => expect(result.current.streamingContent).toBe('Hello World'))

      act(() => result.current.finishFileStreaming('file-1'))
      expect(result.current.streamingFileId).toBeNull()
      expect(result.current.streamingContent).toBe('')
    })

    it('manages diff review edits (enter, replace, accept/reject/reset/all, apply, exit) and agent UI actions', async () => {
      const { result } = await mountLoaded()
      expect(result.current.applyDiffReviewChanges()).toBe('')

      act(() => result.current.enterDiffReview('file-1', 'original content', 'modified content', 'conflict'))
      await waitFor(() => expect(result.current.diffReviewState?.pendingEdits.length).toBeGreaterThan(0))
      expect(result.current.diffReviewState).toMatchObject({ isReviewing: true, fileId: 'file-1', originalContent: 'original content', modifiedContent: 'modified content' })

      const editId = result.current.diffReviewState!.pendingEdits[0]!.id
      act(() => result.current.acceptEdit(editId))
      expect(result.current.diffReviewState?.pendingEdits[0]?.status).toBe('accepted')
      act(() => result.current.resetEdit(editId))
      expect(result.current.diffReviewState?.pendingEdits[0]?.status).toBe('pending')
      act(() => result.current.rejectEdit(editId))
      expect(result.current.diffReviewState?.pendingEdits[0]?.status).toBe('rejected')
      act(() => result.current.acceptAllEdits())
      result.current.diffReviewState?.pendingEdits.forEach((e) => expect(e.status).toBe('accepted'))
      expect(result.current.applyDiffReviewChanges()).toBe('sameadded')
      act(() => result.current.rejectAllEdits())
      result.current.diffReviewState?.pendingEdits.forEach((e) => expect(e.status).toBe('rejected'))

      act(() => result.current.enterDiffReview('file-2', 'other', 'other merged', 'conflict'))
      await waitFor(() => expect(result.current.diffReviewState).toMatchObject({ fileId: 'file-2', originalContent: 'other', modifiedContent: 'other merged', origin: 'conflict' }))
      act(() => result.current.exitDiffReview())
      expect(result.current.diffReviewState).toBeNull()

      act(() => result.current.requestAgentUiAction({ projectId: 'proj-1', action: 'natural_polish', fileId: 'file-1', fileType: 'draft', fileTitle: '第一章' }))
      expect(result.current.pendingAgentUiAction).toMatchObject({ projectId: 'proj-1', action: 'natural_polish', fileId: 'file-1' })
      act(() => result.current.consumeAgentUiAction(result.current.pendingAgentUiAction!.id))
      expect(result.current.pendingAgentUiAction).toBeNull()
    })

    it('queues immediate rejectEdit calls while lazy diffReview module loads', async () => {
      vi.resetModules()
      const { ProjectProvider: FreshProjectProvider, useProject: useFreshProject } = await import('../ProjectContext')
      vi.mocked(projectApi.getAll).mockResolvedValue(mockProjects)
      mockAuthUser(mockUser)
      const freshWrapper = ({ children }: { children: ReactNode }) => <FreshProjectProvider>{children}</FreshProjectProvider>
      const { result } = renderHook(() => useFreshProject(), { wrapper: freshWrapper })
      await waitFor(() => expect(result.current.projects).toHaveLength(2))

      act(() => {
        result.current.enterDiffReview('file-1', 'original content', 'modified content', 'conflict')
        result.current.rejectEdit('edit-0')
      })
      await waitFor(() => expect(result.current.diffReviewState?.fileId).toBe('file-1'))
      expect(result.current.diffReviewState?.pendingEdits[0]?.status).toBe('rejected')
    })

    it('clears streamingFileId, streaming buffer, and diffReviewState on project switch, logout, and user switch', async () => {
      const { result, rerender } = await mountLoaded()

      // 1. Project switch clears diffReviewState + streaming state.
      act(() => {
        result.current.startFileStreaming('file-1')
        result.current.appendFileContent('file-1', 'Secret draft A')
        result.current.enterDiffReview('file-1', 'orig', 'mod', 'conflict')
      })
      await waitFor(() => expect(result.current.diffReviewState?.fileId).toBe('file-1'))
      const otherProjectId = result.current.currentProjectId === 'project-1' ? 'project-2' : 'project-1'
      act(() => result.current.setCurrentProjectId(otherProjectId))
      expect(result.current.streamingFileId).toBeNull()
      expect(result.current.streamingContent).toBe('')
      expect(result.current.diffReviewState).toBeNull()

      // 2. Logout clears streamingFileId, pending flush timer, and diffReviewState (not leaking on re-login).
      act(() => {
        result.current.startFileStreaming('file-2')
        result.current.appendFileContent('file-2', 'Private user A text')
        result.current.enterDiffReview('file-2', 'orig', 'mod', 'conflict')
      })
      await waitFor(() => expect(result.current.diffReviewState?.fileId).toBe('file-2'))
      mockAuthUser(null)
      rerender()
      await waitFor(() => expect(result.current.currentProjectId).toBeNull())
      expect(result.current.streamingFileId).toBeNull()
      expect(result.current.streamingContent).toBe('')
      expect(result.current.diffReviewState).toBeNull()

      // Re-login as same user must NOT resurrect stale streaming/diff state!
      vi.mocked(projectApi.getAll).mockResolvedValue(mockProjects)
      mockAuthUser(mockUser)
      rerender()
      await waitFor(() => expect(result.current.projects).toHaveLength(2))
      expect(result.current.streamingFileId).toBeNull()
      expect(result.current.streamingContent).toBe('')
      expect(result.current.diffReviewState).toBeNull()
    })
  })
})
