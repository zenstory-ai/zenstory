/**
 * Tests for fileApi.uploadDraft - Draft upload API client
 */

import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'

vi.mock('../apiClient', async importOriginal => {
  const actual = await importOriginal<typeof import('../apiClient')>()
  return {
    ...actual,
    api: {},
  }
})

// Mock fetch globally
global.fetch = vi.fn()

describe('fileApi.uploadDraft', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    localStorage.clear()
    localStorage.setItem('access_token', 'test-token')
    localStorage.setItem('refresh_token', 'test-refresh-token')
  })

  afterEach(() => {
    vi.restoreAllMocks()
  })

  // Dynamically import to get fresh module after mock setup
  async function getUploadDraft() {
    const { fileApi } = await import('../api')
    return fileApi.uploadDraft
  }

  it('uploads a file and returns files, total, errors on success', async () => {
    const uploadDraft = await getUploadDraft()
    const mockFile = new File(['chapter content'], 'novel.txt', { type: 'text/plain' })

    const mockResponse = {
      files: [
        {
          id: 'file-1',
          project_id: 'project-1',
          title: 'novel',
          content: 'chapter content',
          file_type: 'draft',
          parent_id: 'folder-1',
          order: 0,
          file_metadata: '{"source":"upload","word_count":2}',
          created_at: '2024-01-01T00:00:00Z',
          updated_at: '2024-01-01T00:00:00Z',
        },
      ],
      total: 1,
      errors: [],
    }

    vi.mocked(global.fetch).mockResolvedValue({
      ok: true,
      json: async () => mockResponse,
    } as Response)

    const result = await uploadDraft('project-1', mockFile)

    expect(result.total).toBe(1)
    expect(result.files).toHaveLength(1)
    expect(result.files[0].title).toBe('novel')
    expect(result.files[0].file_type).toBe('draft')
    expect(result.errors).toHaveLength(0)
    expect(global.fetch).toHaveBeenCalledWith(
      'http://localhost:8000/api/v1/projects/project-1/files/upload-drafts?include_content=false',
      expect.objectContaining({
        method: 'POST',
        headers: expect.objectContaining({
          Authorization: 'Bearer test-token',
          'Accept-Language': expect.any(String),
        }),
        body: expect.any(FormData),
      })
    )
  })

  it('sends FormData with files and optional parent_id', async () => {
    const uploadDraft = await getUploadDraft()
    const mockFile = new File(['content'], 'draft.txt', { type: 'text/plain' })

    vi.mocked(global.fetch).mockResolvedValue({
      ok: true,
      json: async () => ({ files: [], total: 0, errors: [] }),
    } as Response)

    await uploadDraft('project-1', mockFile, 'folder-123')

    const fetchCall = vi.mocked(global.fetch).mock.calls[0]
    const body = fetchCall![1]?.body as FormData

    expect(body.get('files')).toBe(mockFile)
    expect(body.get('parent_id')).toBe('folder-123')
  })

  it('does not send parent_id when omitted', async () => {
    const uploadDraft = await getUploadDraft()
    const mockFile = new File(['content'], 'draft.txt', { type: 'text/plain' })

    vi.mocked(global.fetch).mockResolvedValue({
      ok: true,
      json: async () => ({ files: [], total: 0, errors: [] }),
    } as Response)

    await uploadDraft('project-1', mockFile)

    const fetchCall = vi.mocked(global.fetch).mock.calls[0]
    const body = fetchCall![1]?.body as FormData

    expect(body.get('parent_id')).toBeNull()
  })

  it('handles 401 with token refresh and retries', async () => {
    const uploadDraft = await getUploadDraft()
    const mockFile = new File(['content'], 'draft.txt', { type: 'text/plain' })

    const mockSuccessResponse = {
      files: [{ id: 'file-1', title: 'draft' }],
      total: 1,
      errors: [],
    }

    vi.mocked(global.fetch)
      .mockResolvedValueOnce({
        ok: false,
        status: 401,
        json: async () => ({ detail: 'Unauthorized' }),
      } as Response)
      .mockResolvedValueOnce({
        ok: true,
        status: 200,
        json: async () => ({
          access_token: 'rotated-token',
          refresh_token: 'rotated-refresh-token',
          user: { id: 'user-1' },
        }),
      } as Response)
      .mockResolvedValueOnce({
        ok: true,
        json: async () => mockSuccessResponse,
      } as Response)

    const result = await uploadDraft('project-1', mockFile)

    expect(result.total).toBe(1)
    expect(global.fetch).toHaveBeenCalledTimes(3)
    expect(vi.mocked(global.fetch).mock.calls[1]?.[0]).toContain('/api/auth/refresh')
    expect(vi.mocked(global.fetch).mock.calls[2]?.[1]).toMatchObject({
      headers: { Authorization: 'Bearer rotated-token' },
    })
  })

  it('throws ApiError on server error response', async () => {
    const uploadDraft = await getUploadDraft()
    const mockFile = new File(['content'], 'draft.txt', { type: 'text/plain' })

    vi.mocked(global.fetch).mockResolvedValue({
      ok: false,
      status: 400,
      json: async () => ({ detail: 'Invalid request' }),
    } as Response)

    await expect(uploadDraft('project-1', mockFile)).rejects.toThrow('Invalid request')
  })

  it('throws default error message when error response body is not parseable', async () => {
    const uploadDraft = await getUploadDraft()
    const mockFile = new File(['content'], 'draft.txt', { type: 'text/plain' })

    vi.mocked(global.fetch).mockResolvedValue(new Response('Invalid JSON', { status: 500 }))

    await expect(uploadDraft('project-1', mockFile)).rejects.toThrow()
  })

  it('sends request without auth header when no access token', async () => {
    const uploadDraft = await getUploadDraft()
    const mockFile = new File(['content'], 'draft.txt', { type: 'text/plain' })

    localStorage.removeItem('access_token')

    vi.mocked(global.fetch).mockResolvedValue({
      ok: true,
      json: async () => ({ files: [], total: 0, errors: [] }),
    } as Response)

    await uploadDraft('project-1', mockFile)

    const fetchCall = vi.mocked(global.fetch).mock.calls[0]
    expect(fetchCall![1]?.headers).not.toHaveProperty('Authorization')
    expect(fetchCall![1]?.headers).toHaveProperty('Accept-Language')
  })

  it('returns errors list from partial success response', async () => {
    const uploadDraft = await getUploadDraft()
    const mockFile = new File(['content'], 'draft.txt', { type: 'text/plain' })

    const partialResponse = {
      files: [
        {
          id: 'file-1',
          project_id: 'project-1',
          title: 'valid_draft',
          content: 'content',
          file_type: 'draft',
          parent_id: 'folder-1',
          order: 0,
          file_metadata: '{}',
          created_at: '2024-01-01T00:00:00Z',
          updated_at: '2024-01-01T00:00:00Z',
        },
      ],
      total: 1,
      errors: ['invalid.pdf: ERR_FILE_TYPE_INVALID'],
    }

    vi.mocked(global.fetch).mockResolvedValue({
      ok: true,
      json: async () => partialResponse,
    } as Response)

    const result = await uploadDraft('project-1', mockFile)

    expect(result.total).toBe(1)
    expect(result.errors).toHaveLength(1)
    expect(result.errors[0]).toContain('ERR_FILE_TYPE_INVALID')
  })

  it('omits include_content=false when includeContent option is true', async () => {
    const uploadDraft = await getUploadDraft()
    const mockFile = new File(['content'], 'draft.txt', { type: 'text/plain' })

    vi.mocked(global.fetch).mockResolvedValue({
      ok: true,
      json: async () => ({ files: [], total: 0, errors: [] }),
    } as Response)

    await uploadDraft('project-1', mockFile, undefined, { includeContent: true })

    expect(global.fetch).toHaveBeenCalledWith(
      'http://localhost:8000/api/v1/projects/project-1/files/upload-drafts',
      expect.objectContaining({ method: 'POST' }),
    )
  })
})
