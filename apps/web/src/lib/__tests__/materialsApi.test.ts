import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import {
  materialsApi,
  type BatchImportItem,
  type BatchImportResponse,
  type LibrarySummaryItem,
  type MaterialEntityType,
  type MaterialImportRequest,
  type MaterialImportResponse,
  type MaterialNovel,
  type MaterialPreviewResponse,
  type MaterialUploadResponse,
} from '../materialsApi'

const mockApiGet = vi.fn()
const mockApiPost = vi.fn()
const mockApiDelete = vi.fn()

vi.mock('../apiClient', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../apiClient')>()
  return {
    ...actual,
    api: {
      get: (...args: unknown[]) => mockApiGet(...args),
      post: (...args: unknown[]) => mockApiPost(...args),
      delete: (...args: unknown[]) => mockApiDelete(...args),
    },
  }
})

global.fetch = vi.fn()

const mockJsonResponse = (body: unknown, init: { ok?: boolean; status?: number } = {}) =>
  ({ ok: init.ok ?? true, status: init.status ?? 200, headers: new Headers(), json: async () => body }) as Response

const sampleNovel: MaterialNovel = {
  id: 'novel-1', user_id: 'user-1', title: 'Test Novel', original_filename: 'test.txt',
  file_size: 1024, status: 'completed', total_chapters: 10, chapters_count: 10, total_characters: 5,
  created_at: '2024-01-01T00:00:00Z', updated_at: '2024-01-01T00:00:00Z',
}

describe('materialsApi', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    localStorage.setItem('access_token', 'test-token')
    localStorage.setItem('refresh_token', 'test-refresh')
  })

  afterEach(() => {
    vi.restoreAllMocks()
  })

  describe('GET endpoints', () => {
    const cases: Array<{
      name: string
      call: () => Promise<unknown>
      expectedUrl: string
      sample: unknown
      emptySample?: unknown
    }> = [
      { name: 'list', call: () => materialsApi.list(), expectedUrl: '/api/v1/materials/list', sample: [sampleNovel], emptySample: [] },
      { name: 'get', call: () => materialsApi.get('novel-1'), expectedUrl: '/api/v1/materials/novel-1', sample: sampleNovel },
      { name: 'getTree', call: () => materialsApi.getTree('novel-1'), expectedUrl: '/api/v1/materials/novel-1/tree', sample: { tree: [{ id: 'ch-1', type: 'chapter', title: 'Chapter 1' }] } },
      { name: 'getChapter', call: () => materialsApi.getChapter('novel-1', 'chapter-1'), expectedUrl: '/api/v1/materials/novel-1/chapters/chapter-1', sample: { id: 'chapter-1', novel_id: 'novel-1', chapter_number: 1, title: 'Chapter 1', content: 'Body', word_count: 100, summary: 'Sum', created_at: '2024-01-01T00:00:00Z' } },
      { name: 'getCharacters', call: () => materialsApi.getCharacters('novel-1'), expectedUrl: '/api/v1/materials/novel-1/characters', sample: [{ id: 'char-1', novel_id: 'novel-1', name: 'Hero', aliases: ['The Hero'], created_at: '2024-01-01T00:00:00Z' }], emptySample: [] },
      { name: 'getStories', call: () => materialsApi.getStories('novel-1'), expectedUrl: '/api/v1/materials/novel-1/stories', sample: [{ id: 'story-1', novel_id: 'novel-1', title: 'Main Story', synopsis: 'Plot', created_at: '2024-01-01T00:00:00Z' }], emptySample: [] },
      { name: 'getPlots', call: () => materialsApi.getPlots('novel-1'), expectedUrl: '/api/v1/materials/novel-1/plots', sample: [{ id: 1, chapter_id: 1, index: 0, plot_type: 'climax', description: 'Final battle', characters: null }] },
      { name: 'getStoryLines', call: () => materialsApi.getStoryLines('novel-1'), expectedUrl: '/api/v1/materials/novel-1/storylines', sample: [{ id: 1, novel_id: 1, title: 'Main Plot', description: null, main_characters: null, themes: null, stories_count: 2, created_at: '2024-01-01T00:00:00Z' }] },
      { name: 'getRelationships', call: () => materialsApi.getRelationships('novel-1'), expectedUrl: '/api/v1/materials/novel-1/relationships', sample: [{ id: 1, character_a_id: 1, character_a_name: 'Hero', character_b_id: 2, character_b_name: 'Villain', relationship_type: 'enemy', sentiment: null, description: null }] },
      { name: 'getGoldenFingers', call: () => materialsApi.getGoldenFingers('novel-1'), expectedUrl: '/api/v1/materials/novel-1/goldenfingers', sample: [{ id: 1, novel_id: 1, name: 'System', type: 'system', description: null, first_appearance_chapter_id: null, evolution_history: null, created_at: '2024-01-01T00:00:00Z' }] },
      { name: 'getWorldView', call: () => materialsApi.getWorldView('novel-1'), expectedUrl: '/api/v1/materials/novel-1/worldview', sample: { id: 1, novel_id: 1, power_system: 'Cultivation', world_structure: 'Three realms', key_factions: [{ name: 'Empire', description: 'Ruling' }], special_rules: null, created_at: '2024-01-01T00:00:00Z', updated_at: '2024-01-01T00:00:00Z' }, emptySample: null },
      { name: 'getLibrarySummary', call: () => materialsApi.getLibrarySummary(), expectedUrl: '/api/v1/materials/library-summary', sample: [{ id: 1, title: 'Novel 1', status: 'completed', counts: { characters: 10, worldview: 1, golden_fingers: 3, storylines: 2, relationships: 15 } }] satisfies LibrarySummaryItem[], emptySample: [] },
    ]

    it.each(cases)('$name calls $expectedUrl and returns payload', async ({ call, expectedUrl, sample, emptySample }) => {
      mockApiGet.mockResolvedValueOnce(sample)
      expect(await call()).toEqual(sample)
      expect(mockApiGet).toHaveBeenCalledWith(expectedUrl)

      if (emptySample !== undefined) {
        mockApiGet.mockResolvedValueOnce(emptySample)
        expect(await call()).toEqual(emptySample)
      }

      mockApiGet.mockRejectedValueOnce(new Error('API failed'))
      await expect(call()).rejects.toThrow('API failed')
    })

    it.each<MaterialEntityType>(['characters', 'worldview', 'goldenfingers', 'storylines', 'relationships'])(
      'getPreview requests /api/v1/materials/1/%s/1/preview',
      async (entityType) => {
        const preview: MaterialPreviewResponse = {
          title: 'Preview', markdown: '# Preview', novel_title: 'Novel 1',
          suggested_file_type: 'lore', suggested_folder_name: 'Lore', suggested_file_name: 'Preview',
        }
        mockApiGet.mockResolvedValueOnce(preview)
        expect(await materialsApi.getPreview(1, entityType, 1)).toEqual(preview)
        expect(mockApiGet).toHaveBeenCalledWith(`/api/v1/materials/1/${entityType}/1/preview`)
      },
    )

    it.each([
      { query: 'hero', encoded: 'hero' },
      { query: 'hero & villain', encoded: 'hero%20%26%20villain' },
    ])('searchMaterials encodes "$query"', async ({ query, encoded }) => {
      const results = [{ novel_id: 1, novel_title: 'Novel 1', entity_type: 'characters', entity_id: 1, name: 'Hero' }]
      mockApiGet.mockResolvedValueOnce(results)
      expect(await materialsApi.searchMaterials(query)).toEqual(results)
      expect(mockApiGet).toHaveBeenCalledWith(`/api/v1/materials/search?q=${encoded}`)
    })
  })

  describe('mutations (delete, retry, importToProject, batchImport)', () => {
    it('deletes and retries materials and propagates errors', async () => {
      mockApiDelete.mockResolvedValueOnce({ message: 'Deleted' })
      await materialsApi.delete('novel-1')
      expect(mockApiDelete).toHaveBeenCalledWith('/api/v1/materials/novel-1')

      mockApiDelete.mockRejectedValueOnce(new Error('Not found'))
      await expect(materialsApi.delete('novel-1')).rejects.toThrow('Not found')

      mockApiPost.mockResolvedValueOnce({ message: 'Retry scheduled' })
      expect(await materialsApi.retry('novel-1')).toEqual({ message: 'Retry scheduled' })
      expect(mockApiPost).toHaveBeenCalledWith('/api/v1/materials/novel-1/retry')

      mockApiPost.mockRejectedValueOnce(new Error('Retry failed'))
      await expect(materialsApi.retry('novel-1')).rejects.toThrow('Retry failed')
    })

    it.each<MaterialImportRequest>([
      { project_id: 'project-1', novel_id: 1, entity_type: 'characters', entity_id: 1, file_name: 'Hero', target_folder_id: 'folder-1' },
      { project_id: 'project-1', novel_id: 1, entity_type: 'worldview', entity_id: 1 },
    ])('importToProject posts payload', async (req) => {
      const resp: MaterialImportResponse = { file_id: 'file-1', title: 'Hero', folder_name: 'Characters', file_type: 'character' }
      mockApiPost.mockResolvedValueOnce(resp)
      expect(await materialsApi.importToProject(req)).toEqual(resp)
      expect(mockApiPost).toHaveBeenCalledWith('/api/v1/materials/import', req)
    })

    it('importToProject propagates API errors', async () => {
      mockApiPost.mockRejectedValueOnce(new Error('Import failed'))
      await expect(
        materialsApi.importToProject({ project_id: 'project-1', novel_id: 1, entity_type: 'characters', entity_id: 1 }),
      ).rejects.toThrow('Import failed')
    })

    it.each([
      { label: 'all succeed', failed_count: 0, resultCount: 2 },
      { label: 'partial failure', failed_count: 1, resultCount: 1 },
      { label: 'all fail', failed_count: 2, resultCount: 0 },
    ])('batchImport handles $label', async ({ failed_count, resultCount }) => {
      const items: BatchImportItem[] = [
        { novel_id: 1, entity_type: 'characters', entity_id: 1 },
        { novel_id: 1, entity_type: 'worldview', entity_id: 2 },
      ]
      const resp: BatchImportResponse = {
        results: Array.from({ length: resultCount }, (_, i) => ({
          file_id: `file-${i + 1}`, title: `Item ${i + 1}`, folder_name: 'Characters', file_type: 'character',
        })),
        failed_count,
      }
      mockApiPost.mockResolvedValueOnce(resp)
      const actual = await materialsApi.batchImport('project-1', items)
      expect(actual).toEqual(resp)
      expect(mockApiPost).toHaveBeenCalledWith('/api/v1/materials/batch-import', { project_id: 'project-1', items })
    })

    it('batchImport propagates API errors', async () => {
      mockApiPost.mockRejectedValueOnce(new Error('Batch import failed'))
      await expect(
        materialsApi.batchImport('project-1', [{ novel_id: 1, entity_type: 'characters', entity_id: 1 }]),
      ).rejects.toThrow('Batch import failed')
    })
  })

  describe('upload', () => {
    const mockFile = new File(['test content'], 'test.txt', { type: 'text/plain' })
    const uploadResp: MaterialUploadResponse = { novel_id: 'novel-1', message: 'Upload successful', status: 'pending' }

    it('uploads file with optional custom title and Accept-Language header', async () => {
      localStorage.setItem('zenstory-language', 'ja')
      try {
        vi.mocked(global.fetch).mockResolvedValue(mockJsonResponse(uploadResp))
        expect(await materialsApi.upload(mockFile)).toEqual(uploadResp)
        expect(global.fetch).toHaveBeenCalledWith(
          expect.stringContaining('/api/v1/materials/upload'),
          expect.objectContaining({
            method: 'POST',
            headers: expect.objectContaining({
              Authorization: 'Bearer test-token',
              'Accept-Language': 'ja',
            }),
            body: expect.any(FormData),
          }),
        )

        await materialsApi.upload(mockFile, 'Custom Title')
        const [url, init] = vi.mocked(global.fetch).mock.calls[1]
        expect(url).toContain('/api/v1/materials/upload?title=Custom+Title')
        expect((init?.body as FormData).get('file')).toBe(mockFile)
      } finally {
        localStorage.removeItem('zenstory-language')
      }
    })

    it('handles 401 with token refresh', async () => {
      vi.mocked(global.fetch)
        .mockResolvedValueOnce(mockJsonResponse({ detail: 'Unauthorized' }, { ok: false, status: 401 }))
        .mockResolvedValueOnce(mockJsonResponse({ access_token: 'rotated-test-token', refresh_token: 'rotated-test-refresh', user: { id: 'user-1' } }))
        .mockResolvedValueOnce(mockJsonResponse(uploadResp))

      expect(await materialsApi.upload(mockFile)).toEqual(uploadResp)
      expect(global.fetch).toHaveBeenCalledTimes(3)
      expect(vi.mocked(global.fetch).mock.calls[1]?.[0]).toContain('/api/auth/refresh')
      expect(vi.mocked(global.fetch).mock.calls[2]?.[1]).toMatchObject({ headers: { Authorization: 'Bearer rotated-test-token' } })
    })

    it('throws structured ApiError on JSON/over-limit/non-JSON/network upload failures', async () => {
      vi.mocked(global.fetch).mockResolvedValueOnce(mockJsonResponse({ detail: 'Invalid file format' }, { ok: false, status: 400 }))
      await expect(materialsApi.upload(mockFile)).rejects.toThrow('Invalid file format')

      vi.mocked(global.fetch).mockResolvedValueOnce(
        mockJsonResponse({ error_code: 'ERR_FILE_CONTENT_TOO_LONG', error_detail: { char_count: 312000, limit: 300000, trial_chapters: 20 } }, { ok: false, status: 400 }),
      )
      await expect(materialsApi.upload(mockFile)).rejects.toMatchObject({
        status: 400, errorCode: 'ERR_FILE_CONTENT_TOO_LONG', rawMessage: 'ERR_FILE_CONTENT_TOO_LONG',
        details: { char_count: 312000, limit: 300000, trial_chapters: 20 },
      })

      vi.mocked(global.fetch).mockResolvedValueOnce({ ok: false, status: 502, json: async () => { throw new Error('Invalid JSON') } } as Response)
      await expect(materialsApi.upload(mockFile)).rejects.toMatchObject({ status: 502, rawMessage: 'API error: 502' })

      vi.mocked(global.fetch).mockRejectedValueOnce(new Error('Network error'))
      await expect(materialsApi.upload(mockFile)).rejects.toThrow('Network error')
    })
  })

  describe('exportBreakdown', () => {
    it('downloads breakdown TXT using server Content-Disposition filename and Accept-Language', async () => {
      localStorage.setItem('zenstory-language', 'en')
      const createObjectURLSpy = vi.spyOn(URL, 'createObjectURL').mockReturnValue('blob:material-export')
      const revokeObjectURLSpy = vi.spyOn(URL, 'revokeObjectURL').mockImplementation(() => {})
      const clickSpy = vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(() => {})
      const appendSpy = vi.spyOn(document.body, 'appendChild')

      vi.mocked(global.fetch).mockResolvedValue({
        ok: true, status: 200,
        headers: new Headers({ 'Content-Disposition': "attachment; filename*=UTF-8''Star%20Blade_breakdown.txt" }),
        blob: async () => new Blob(['# Star Blade'], { type: 'text/plain;charset=utf-8' }),
      } as Response)

      expect(await materialsApi.exportBreakdown('novel-1', 'Fallback Title')).toEqual({ filename: 'Star Blade_breakdown.txt' })
      expect(global.fetch).toHaveBeenCalledWith(
        'http://localhost:8000/api/v1/materials/novel-1/export',
        expect.objectContaining({ method: 'GET', headers: { 'Accept-Language': 'en', Authorization: 'Bearer test-token' } }),
      )
      expect(createObjectURLSpy).toHaveBeenCalledOnce()
      const anchor = appendSpy.mock.calls.find(([node]) => node instanceof HTMLAnchorElement)?.[0] as HTMLAnchorElement
      expect(anchor?.download).toBe('Star Blade_breakdown.txt')
      expect(clickSpy).toHaveBeenCalledOnce()
      expect(revokeObjectURLSpy).toHaveBeenCalledWith('blob:material-export')
      localStorage.removeItem('zenstory-language')
    })

    it('falls back to sanitized title when Content-Disposition is absent and retries once on 401', async () => {
      vi.spyOn(URL, 'createObjectURL').mockReturnValue('blob:fallback-export')
      vi.spyOn(URL, 'revokeObjectURL').mockImplementation(() => {})
      vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(() => {})

      vi.mocked(global.fetch)
        .mockResolvedValueOnce(mockJsonResponse({ error_code: 'ERR_AUTH_TOKEN_EXPIRED' }, { ok: false, status: 401 }))
        .mockResolvedValueOnce(mockJsonResponse({ access_token: 'rotated-export-token', refresh_token: 'rotated-export-refresh', user: { id: 'user-1' } }))
        .mockResolvedValueOnce({
          ok: true, status: 200, headers: new Headers(),
          blob: async () => new Blob(['# 九天斩神诀'], { type: 'text/plain;charset=utf-8' }),
        } as Response)

      localStorage.setItem('zenstory-language', 'zh')
      try {
        expect(await materialsApi.exportBreakdown('novel-9', '九天/斩神诀: 卷一')).toEqual({ filename: '九天 斩神诀 卷一_拆解.txt' })
        expect(global.fetch).toHaveBeenCalledTimes(3)
        expect(vi.mocked(global.fetch).mock.calls[1]?.[0]).toContain('/api/auth/refresh')
      } finally {
        localStorage.removeItem('zenstory-language')
      }
    })

    it.each([
      ['zh', '素材_拆解.txt'],
      ['zh-TW', '素材_拆解.txt'],
      ['en', 'material_breakdown.txt'],
      ['id', 'referensi_bedah.txt'],
      ['pt', 'material_analise.txt'],
      ['es', 'material_analisis.txt'],
      ['ja', '資料_分析.txt'],
      ['ko', '자료_분석.txt'],
      ['vi', 'tu-lieu_phan-tich.txt'],
    ])('uses localized fallback filename for %s when title and Content-Disposition are absent', async (locale, expected) => {
      vi.spyOn(URL, 'createObjectURL').mockReturnValue('blob:fallback-export')
      vi.spyOn(URL, 'revokeObjectURL').mockImplementation(() => {})
      vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(() => {})
      vi.mocked(global.fetch).mockResolvedValueOnce({
        ok: true, status: 200, headers: new Headers(),
        blob: async () => new Blob(['# Breakdown'], { type: 'text/plain;charset=utf-8' }),
      } as Response)

      localStorage.setItem('zenstory-language', locale)
      try {
        expect(await materialsApi.exportBreakdown('novel-2')).toEqual({ filename: expected })
      } finally {
        localStorage.removeItem('zenstory-language')
      }
    })

    it('throws structured ApiError without downloading on 404 or non-JSON 502', async () => {
      const clickSpy = vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(() => {})

      vi.mocked(global.fetch).mockResolvedValueOnce(mockJsonResponse({ error_code: 'ERR_MATERIAL_EXPORT_EMPTY' }, { ok: false, status: 404 }))
      await expect(materialsApi.exportBreakdown('novel-1')).rejects.toMatchObject({
        status: 404, rawMessage: 'ERR_MATERIAL_EXPORT_EMPTY', errorCode: 'ERR_MATERIAL_EXPORT_EMPTY',
      })

      vi.mocked(global.fetch).mockResolvedValueOnce({
        ok: false, status: 502, headers: new Headers(),
        json: async () => { throw new SyntaxError('Unexpected token <') },
      } as Response)
      await expect(materialsApi.exportBreakdown('novel-1')).rejects.toMatchObject({ status: 502, rawMessage: 'API error: 502' })
      expect(clickSpy).not.toHaveBeenCalled()
    })
  })

  describe('getEntityNavigation', () => {
    it.each([
      { entityType: 'characters' as const, response: [{ id: '11', name: 'Hero', novel_id: 'novel-1', aliases: ['Old'], description: 'Legacy', created_at: '2024-01-01T00:00:00Z' }], expected: [{ id: 11, name: 'Hero' }] },
      { entityType: 'goldenfingers' as const, response: [{ id: 12, name: 'System', description: 'Legacy' }], expected: [{ id: 12, name: 'System' }] },
      { entityType: 'storylines' as const, response: [{ id: 13, title: 'Main line', description: 'Legacy' }], expected: [{ id: 13, name: 'Main line' }] },
      { entityType: 'stories' as const, response: [{ id: '14', title: 'First arc', synopsis: 'Legacy' }], expected: [{ id: 14, name: 'First arc' }] },
      { entityType: 'relationships' as const, response: [{ id: 15, character_a_name: 'Hero', character_b_name: 'Friend', description: 'Legacy' }], expected: [{ id: 15, name: 'Hero ↔ Friend' }] },
    ])('requests $entityType navigation projection and maps legacy full payloads', async ({ entityType, response, expected }) => {
      mockApiGet.mockResolvedValue(response)
      expect(await materialsApi.getEntityNavigation('novel-1', entityType)).toEqual(expected)
      expect(mockApiGet).toHaveBeenCalledExactlyOnceWith(`/api/v1/materials/novel-1/${entityType}?navigation=true`)
    })

    it('preserves the existing trimmed 30-character worldview label', async () => {
      const worldStructure = `  ${'天地玄黄'.repeat(8)}  `
      mockApiGet.mockResolvedValue({ id: 16, world_structure: worldStructure, power_system: 'Full legacy field' })
      expect(await materialsApi.getEntityNavigation('novel-1', 'worldview')).toEqual([{ id: 16, name: worldStructure.substring(0, 30) }])
      expect(mockApiGet).toHaveBeenCalledExactlyOnceWith('/api/v1/materials/novel-1/worldview?navigation=true')
    })

    it.each([null, { id: 17, world_structure: null }, { id: 18, world_structure: '   ' }])(
      'maps an absent or unnamed worldview without inventing a label',
      async (response) => {
        mockApiGet.mockResolvedValue(response)
        expect(await materialsApi.getEntityNavigation('novel-1', 'worldview')).toEqual(response === null ? [] : [{ id: response.id, name: '' }])
      },
    )
  })

  it('no longer exposes the unused timeline endpoint', () => {
    expect('getTimeline' in materialsApi).toBe(false)
  })
})
