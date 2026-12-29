import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest'
import type { CreateSkillRequest } from '../../types'

const analyticsMocks = vi.hoisted(() => ({
  trackEventMock: vi.fn(),
  captureExceptionMock: vi.fn(),
}))

vi.mock('../apiClient', async (importOriginal) => {
  const actual = await importOriginal<typeof import('../apiClient')>()
  const { resolveApiErrorMessage } = await import('../errorHandler')
  class MockApiError extends Error {
    status: number
    rawMessage: string
    errorCode?: string
    details?: Record<string, unknown>
    constructor(status: number, message: string, details?: Record<string, unknown>) {
      super(message)
      this.status = status
      this.name = 'ApiError'
      this.rawMessage = message
      this.errorCode = message.startsWith('ERR_') ? message : undefined
      this.details = details
    }
  }
  const apiErrorFromPayload = vi.fn((status: number, payload: unknown) =>
    new MockApiError(status, resolveApiErrorMessage(payload, `API error: ${status}`), actual.errorDetailObject(payload)),
  )
  const getAccessToken = vi.fn(() => 'test-token')
  const getApiBase = vi.fn(() => '')
  return {
    resolveOwnedAuthSession: actual.resolveOwnedAuthSession,
    errorDetailObject: actual.errorDetailObject,
    api: { get: vi.fn(), post: vi.fn(), put: vi.fn(), patch: vi.fn(), delete: vi.fn() },
    getAccessToken,
    getApiBase,
    tryRefreshToken: vi.fn(),
    ApiError: MockApiError,
    apiErrorFromPayload,
    getCurrentRequestLanguage: () => {
      const stored = (localStorage.getItem('zenstory-language') || '').split('-')[0].toLowerCase()
      return stored === 'zh' || stored === 'en' ? stored : 'en'
    },
    readApiError: async (response: Response) => {
      let errorData: unknown = null
      try { errorData = await response.json() } catch { /* Non-JSON body */ }
      return apiErrorFromPayload(response.status, errorData)
    },
    authenticatedFetch: async (endpoint: string, init: RequestInit = {}, options?: { includeLanguage?: boolean }) => {
      const token = getAccessToken()
      const headers: Record<string, string> = {
        ...(options?.includeLanguage ? { 'Accept-Language': localStorage.getItem('zenstory-language') || 'zh' } : {}),
        ...((init.headers as Record<string, string> | undefined) ?? {}),
        ...(token ? { Authorization: `Bearer ${token}` } : {}),
      }
      return fetch(`${getApiBase()}${endpoint}`, {
        ...init,
        headers: Object.keys(headers).length > 0 ? headers : undefined,
      })
    },
  }
})

vi.mock('../analytics', () => ({
  trackEvent: analyticsMocks.trackEventMock,
  captureException: analyticsMocks.captureExceptionMock,
}))

import { authApi, projectApi, fileApi, fileVersionApi, exportApi, skillsApi, publicSkillsApi } from '../api'
import { ApiError, api, apiErrorFromPayload } from '../apiClient'

const mockApi = vi.mocked(api)
const mockFetchJson = (body: unknown, ok = true, status = 200) => {
  const fn = vi.fn().mockResolvedValue({ ok, status, json: async () => body })
  global.fetch = fn
  return fn
}
const mockFetchNonJson = (status: number) => {
  global.fetch = vi.fn().mockResolvedValue({
    ok: false,
    status,
    json: async () => { throw new SyntaxError('Unexpected token < in JSON') },
  })
}

describe('api', () => {
  beforeEach(() => {
    vi.clearAllMocks()
    localStorage.clear()
  })

  afterEach(() => {
    vi.restoreAllMocks()
  })

  describe('authApi', () => {
    it('registers and rejects on registration error', async () => {
      const resp = { access_token: 'token', refresh_token: 'refresh', user: { id: '1', username: 'test' } }
      mockFetchJson(resp)
      expect(await authApi.register({ username: 'testuser', email: 'test@example.com', password: 'password123' })).toEqual(resp)

      mockFetchJson({ detail: 'Email already exists' }, false, 400)
      await expect(authApi.register({ username: 'testuser', email: 'test@example.com', password: 'password123' }))
        .rejects.toThrow('Email already exists')
    })

    it('logs in via FormData and preserves structured error/non-JSON responses', async () => {
      const resp = { access_token: 'token', refresh_token: 'refresh', user: { id: '1', username: 'test' } }
      const fn = mockFetchJson(resp)
      expect(await authApi.login('testuser', 'password123')).toEqual(resp)
      expect(fn.mock.calls[0][1].body).toBeInstanceOf(FormData)

      mockFetchJson({ detail: 'Invalid credentials' }, false, 401)
      await expect(authApi.login('testuser', 'wrongpassword')).rejects.toThrow('Invalid credentials')

      mockFetchJson({ detail: 'ERR_AUTH_EMAIL_NOT_VERIFIED', error_code: 'ERR_AUTH_EMAIL_NOT_VERIFIED', error_detail: { email: 'pending@example.com' } }, false, 403)
      const failure = await authApi.login('pending_writer', 'password123').catch((e: unknown) => e)
      expect(failure).toBeInstanceOf(ApiError)
      expect((failure as ApiError).message).toBe('ERR_AUTH_EMAIL_NOT_VERIFIED')
      expect((failure as ApiError).details).toEqual({ email: 'pending@example.com' })

      mockFetchNonJson(502)
      await expect(authApi.login('testuser', 'password123')).rejects.toSatisfy((err: unknown) =>
        err instanceof ApiError && err.status === 502 && err.errorCode !== 'ERR_AUTH_INVALID_CREDENTIALS' && err.message === 'API error: 502',
      )
    })

    it('resendVerification keeps cooldown seconds and sends active language', async () => {
      mockFetchJson({ detail: 'ERR_AUTH_VERIFICATION_COOLDOWN', error_code: 'ERR_AUTH_VERIFICATION_COOLDOWN', error_detail: { retry_after_seconds: 42 } }, false, 429)
      const failure = await authApi.resendVerification('pending@example.com').catch((e: unknown) => e)
      expect(failure).toBeInstanceOf(ApiError)
      expect((failure as ApiError).message).toBe('ERR_AUTH_VERIFICATION_COOLDOWN')
      expect((failure as ApiError).details).toEqual({ retry_after_seconds: 42 })

      localStorage.setItem('zenstory-language', 'en')
      const fn = mockFetchJson({ message: 'Verification code resent', email: 'pending@example.com' })
      await authApi.resendVerification('pending@example.com')
      expect(fn).toHaveBeenCalledWith(
        expect.stringContaining('/api/auth/resend-verification'),
        expect.objectContaining({
          method: 'POST',
          headers: expect.objectContaining({ 'Content-Type': 'application/json', 'Accept-Language': 'en' }),
          body: JSON.stringify({ email: 'pending@example.com', language: 'en' }),
        }),
      )
    })

    it('verifyEmail handles success, invalid code, and non-JSON 503', async () => {
      mockFetchJson({ message: 'Email verified' })
      expect(await authApi.verifyEmail('test@example.com', '123456')).toEqual({ message: 'Email verified' })

      mockFetchJson({ detail: 'Invalid verification code' }, false, 400)
      await expect(authApi.verifyEmail('test@example.com', 'wrong')).rejects.toThrow('Invalid verification code')

      mockFetchNonJson(503)
      await expect(authApi.verifyEmail('test@example.com', '123456')).rejects.toSatisfy((err: unknown) =>
        err instanceof ApiError && err.status === 503 && err.errorCode !== 'ERR_AUTH_INVALID_VERIFICATION_CODE' && err.message === 'API error: 503',
      )
    })
  })

  describe('CRUD endpoint wiring (projectApi, fileApi, fileVersionApi, skillsApi, publicSkillsApi)', () => {
    const newSkill = { name: 'Test Skill', triggers: ['Test trigger'], instructions: 'Test prompt' } satisfies CreateSkillRequest

    it.each<Array<unknown>>([
      ['projectApi.getAll', 'get', () => projectApi.getAll(), ['/api/v1/projects'], [{ id: '1', name: 'P1' }]],
      ['projectApi.get', 'get', () => projectApi.get('1'), ['/api/v1/projects/1'], { id: '1' }],
      ['projectApi.create', 'post', () => projectApi.create({ name: 'New', description: 'T' }), ['/api/v1/projects', { name: 'New', description: 'T' }], { id: '1' }],
      ['projectApi.update', 'put', () => projectApi.update('1', { name: 'Upd' }), ['/api/v1/projects/1', { name: 'Upd' }], { id: '1' }],
      ['projectApi.delete', 'delete', () => projectApi.delete('1'), ['/api/v1/projects/1'], undefined],
      ['projectApi.patch', 'patch', () => projectApi.patch('1', { summary: 'S', current_phase: 'Drafting' }), ['/api/v1/projects/1', { summary: 'S', current_phase: 'Drafting' }], { id: '1' }],
      ['projectApi.getTemplates', 'get', () => projectApi.getTemplates(), ['/api/v1/project-templates'], { novel: { name: 'Novel' } }],
      ['fileApi.get', 'get', () => fileApi.get('1'), ['/api/v1/files/1'], { id: '1', title: 'F1', content: 'c' }],
      ['fileApi.delete', 'delete', () => fileApi.delete('1'), ['/api/v1/files/1'], undefined],
      ['fileApi.delete recursive', 'delete', () => fileApi.delete('1', true), ['/api/v1/files/1?recursive=true'], undefined],
      ['fileApi.getTree', 'get', () => fileApi.getTree('project-1'), ['/api/v1/projects/project-1/file-tree'], { tree: [] }],
      ['fileVersionApi.getVersions', 'get', () => fileVersionApi.getVersions('f1'), ['/api/v1/files/f1/versions'], { versions: [], total: 0 }],
      ['fileVersionApi.getVersions query', 'get', () => fileVersionApi.getVersions('f1', { limit: 10, offset: 5, includeAutoSave: true }), ['/api/v1/files/f1/versions?limit=10&offset=5&include_auto_save=true'], { versions: [], total: 0 }],
      ['fileVersionApi.compare', 'get', () => fileVersionApi.compare('f1', 1, 2), ['/api/v1/files/f1/versions/compare?v1=1&v2=2'], { file_id: 'f1' }],
      ['fileVersionApi.rollback legacy', 'post', () => fileVersionApi.rollback('f1', 1), ['/api/v1/files/f1/versions/1/rollback'], { new_version_number: 3 }],
      ['fileVersionApi.rollback token', 'post', () => fileVersionApi.rollback('f1', 7, '2026-10-06T12:34:56.000Z'), ['/api/v1/files/f1/versions/7/rollback', { expected_updated_at: '2026-10-06T12:34:56.000Z' }], { success: true }],
      ['skillsApi.list', 'get', () => skillsApi.list(), ['/api/v1/skills'], { skills: [], total: 0 }],
      ['skillsApi.create', 'post', () => skillsApi.create(newSkill), ['/api/v1/skills', newSkill], { id: '1', ...newSkill }],
      ['skillsApi.update', 'put', () => skillsApi.update('1', { name: 'Updated' } as { name: string }), ['/api/v1/skills/1', { name: 'Updated' }], { id: '1', name: 'Updated' }],
      ['skillsApi.delete', 'delete', () => skillsApi.delete('1'), ['/api/v1/skills/1'], { success: true }],
      ['skillsApi.batchUpdate', 'post', () => skillsApi.batchUpdate(['1', '2', '3'], 'enable'), ['/api/v1/skills/batch-update', { skill_ids: ['1', '2', '3'], action: 'enable' }], { success: true, updated_count: 3 }],
      ['publicSkillsApi.list', 'get', () => publicSkillsApi.list({ category: 'writing', search: 'test', page: 1, page_size: 10 }), ['/api/v1/public-skills?category=writing&search=test&page=1&page_size=10'], { skills: [], total: 0 }],
      ['publicSkillsApi.get', 'get', () => publicSkillsApi.get('1'), ['/api/v1/public-skills/1'], { id: '1' }],
      ['publicSkillsApi.getCategories', 'get', () => publicSkillsApi.getCategories(), ['/api/v1/public-skills/categories'], { categories: [] }],
      ['publicSkillsApi.add', 'post', () => publicSkillsApi.add('1'), ['/api/v1/public-skills/1/add'], { success: true, added_skill_id: '123' }],
      ['publicSkillsApi.remove', 'delete', () => publicSkillsApi.remove('1'), ['/api/v1/public-skills/1/remove'], { success: true }],
    ])('%s delegates to mockApi.%s', async (_name, method, call, expectedArgs, mockResult) => {
      const m = mockApi[method as keyof typeof mockApi] as ReturnType<typeof vi.fn>
      m.mockResolvedValueOnce(mockResult)
      const res = await (call as () => Promise<unknown>)()
      expect(res).toEqual(mockResult)
      expect(m).toHaveBeenCalledWith(...(expectedArgs as unknown[]))
    })

    it('fileVersionApi.rollback sends content hash with card metadata', async () => {
      mockApi.post.mockResolvedValue({ success: true })
      const hash = 'd'.repeat(64)
      await fileVersionApi.rollback('f1', 7, '2026-10-06T12:34:56.000Z', {
        chatMessageId: 'm1', toolUseId: 't1', expectedAfterContentSha256: hash,
      })
      expect(mockApi.post).toHaveBeenCalledWith('/api/v1/files/f1/versions/7/rollback', {
        expected_updated_at: '2026-10-06T12:34:56.000Z',
        chat_message_id: 'm1',
        tool_use_id: 't1',
        expected_after_content_sha256: hash,
      })
    })
  })

  describe('fileApi validation, analytics, throttling & upload', () => {
    it('rejects body-sized title before POST and permits 255-codepoint emoji title', async () => {
      const input = { title: '设定'.repeat(1600), content: '原始正文' }
      await expect(fileApi.create('project-1', input)).rejects.toMatchObject({ status: 422 })
      expect(mockApi.post).not.toHaveBeenCalled()
      expect(input.title).toHaveLength(3200)
      expect(input.content).toBe('原始正文')

      await expect(fileApi.update('file-1', { title: '😀'.repeat(256) })).rejects.toMatchObject({ status: 422 })
      expect(mockApi.put).not.toHaveBeenCalled()
      mockApi.post.mockResolvedValue({ id: 'file-1' })
      await fileApi.create('project-1', { title: '😀'.repeat(255), content: '正文'.repeat(4000) })
      expect(mockApi.post).toHaveBeenCalled()
    })

    it('tracks file_created and file_saved, throttling file_saved per file every 5 minutes', async () => {
      const newFile = { title: 'New File', file_type: 'draft', content: 'content' }
      mockApi.post.mockResolvedValue({ id: '1', ...newFile })
      await fileApi.create('project-1', newFile)
      expect(analyticsMocks.trackEventMock).toHaveBeenCalledWith(
        'file_created',
        expect.objectContaining({ project_id: 'project-1', file_id: '1', file_type: 'draft' }),
      )

      vi.useFakeTimers()
      try {
        vi.setSystemTime(new Date('2026-10-05T00:00:00Z'))
        mockApi.put.mockResolvedValue({ id: 'throttled-file', project_id: 'p1' })
        analyticsMocks.trackEventMock.mockClear()
        const fileSavedCalls = () =>
          analyticsMocks.trackEventMock.mock.calls.filter(([name, props]) =>
            name === 'file_saved' && (props as { file_id?: string }).file_id === 'throttled-file')

        await fileApi.update('throttled-file', { content: 'a' })
        expect(mockApi.put).toHaveBeenCalledWith(
          '/api/v1/files/throttled-file?include_content=false',
          { content: 'a' },
        )
        await fileApi.update('throttled-file', { content: 'ab' }, { includeContent: true })
        expect(mockApi.put).toHaveBeenLastCalledWith(
          '/api/v1/files/throttled-file',
          { content: 'ab' },
        )
        vi.setSystemTime(new Date('2026-10-05T00:04:59Z'))
        await fileApi.update('throttled-file', { content: 'abc' })
        expect(fileSavedCalls()).toHaveLength(1)

        await fileApi.update('other-file', { content: 'x' })
        expect(analyticsMocks.trackEventMock).toHaveBeenCalledWith('file_saved', expect.objectContaining({ file_id: 'other-file' }))

        vi.setSystemTime(new Date('2026-10-05T00:05:00Z'))
        await fileApi.update('throttled-file', { content: 'abcd' })
        expect(fileSavedCalls()).toHaveLength(2)
      } finally {
        vi.useRealTimers()
      }
    })

    it('passes include_instructions query parameter on skillsApi.list and skillsApi.mySkills', async () => {
      mockApi.get.mockResolvedValue({ skills: [], total: 0 })
      await skillsApi.list({ includeInstructions: false })
      expect(mockApi.get).toHaveBeenLastCalledWith('/api/v1/skills?include_instructions=false')

      await skillsApi.list({ includeInstructions: true })
      expect(mockApi.get).toHaveBeenLastCalledWith('/api/v1/skills?include_instructions=true')

      mockApi.get.mockResolvedValue({ user_skills: [], added_skills: [], total: 0 })
      await skillsApi.mySkills({ search: 'plot', includeInstructions: false })
      expect(mockApi.get).toHaveBeenLastCalledWith(
        '/api/v1/skills/my-skills?search=plot&include_instructions=false',
      )

      mockApi.get.mockResolvedValue({ id: 'skill-1', instructions: 'full' })
      await skillsApi.get('skill-1')
      expect(mockApi.get).toHaveBeenLastCalledWith('/api/v1/skills/skill-1')
    })

    it('uploads txt/md files and rejects invalid type, oversized file, or server error', async () => {
      mockFetchJson({ id: '1', title: 'uploaded.txt', file_type: 'material' })
      const txtFile = new File(['test content'], 'test.txt', { type: 'text/plain' })
      expect(await fileApi.upload('project-1', txtFile)).toEqual({ id: '1', title: 'uploaded.txt', file_type: 'material' })
      expect(analyticsMocks.trackEventMock).toHaveBeenCalledWith(
        'material_uploaded',
        expect.objectContaining({ project_id: 'project-1', file_id: '1', file_size_bytes: txtFile.size }),
      )

      mockFetchJson({ id: '2', title: '设定', file_type: 'snippet' })
      await fileApi.upload('project-1', new File(['# 设定'], '设定.MD', { type: 'text/markdown' }))
      expect(analyticsMocks.trackEventMock).toHaveBeenCalledWith(
        'material_uploaded',
        expect.objectContaining({ project_id: 'project-1', file_extension: 'md' }),
      )

      global.fetch = vi.fn()
      await expect(fileApi.upload('project-1', new File(['x'], 'test.docx', { type: 'application/octet-stream' }))).rejects.toThrow('ERR_FILE_TYPE_INVALID')
      expect(global.fetch).not.toHaveBeenCalled()
      expect(analyticsMocks.trackEventMock).toHaveBeenCalledWith('material_upload_failed', expect.objectContaining({ reason: 'invalid_file_type' }))

      await expect(fileApi.upload('project-1', new File([new Uint8Array(2_000_001).fill(0xff)], 'big.txt', { type: 'text/plain' }))).rejects.toThrow('ERR_FILE_TOO_LARGE')
      expect(global.fetch).not.toHaveBeenCalled()
      expect(analyticsMocks.trackEventMock).toHaveBeenCalledWith('material_upload_failed', expect.objectContaining({ reason: 'file_too_large' }))

      mockFetchJson({ detail: 'Invalid file type' }, false, 400)
      await expect(fileApi.upload('project-1', new File(['test'], 'test.txt', { type: 'text/plain' }))).rejects.toThrow('Invalid file type')
      expect(analyticsMocks.trackEventMock).toHaveBeenCalledWith('material_upload_failed', expect.objectContaining({ reason: 'request_failed', status: 400 }))
      expect(analyticsMocks.captureExceptionMock).toHaveBeenCalledTimes(1)
    })

    it('counts a UTF-8 upload like the server and refuses it before sending when it is over the limit', async () => {
      global.fetch = vi.fn()
      const tooLong = new File(['\ufeff' + '字'.repeat(199_999) + '𠮷'], 'book.txt', { type: 'text/plain' })
      await expect(fileApi.upload('project-1', tooLong)).rejects.toMatchObject({
        errorCode: 'ERR_FILE_CONTENT_TOO_LONG',
        details: { char_count: 200_001, limit: 200_000 },
      })
      // Over the byte limit too, but a manuscript import could take it: say how long it is.
      await expect(fileApi.upload('project-1', new File(['字'.repeat(700_000)], 'novel.txt'))).rejects.toMatchObject({
        errorCode: 'ERR_FILE_CONTENT_TOO_LONG',
        details: { char_count: 700_000, limit: 200_000 },
      })
      await expect(fileApi.upload('project-1', new File(['x'.repeat(8_000_001)], 'huge.txt'))).rejects.toMatchObject({
        errorCode: 'ERR_FILE_TOO_LARGE',
      })
      expect(global.fetch).not.toHaveBeenCalled()
      expect(analyticsMocks.trackEventMock).toHaveBeenCalledWith('material_upload_failed', expect.objectContaining({ reason: 'content_too_long' }))

      const fetchMock = mockFetchJson({ id: '1', title: 'book', file_type: 'snippet' })
      await fileApi.upload('project-1', new File(['字'.repeat(199_999) + '𠮷'], 'book.txt', { type: 'text/plain' }))
      expect(fetchMock).toHaveBeenCalledTimes(1)

      // Not UTF-8 (GBK bytes): only the server knows how it will read the file.
      const gbk = new Uint8Array(400_002).map((_, index) => (index % 2 === 0 ? 0xd7 : 0xd6))
      await fileApi.upload('project-1', new File([gbk], 'book.txt', { type: 'text/plain' }))
      expect(fetchMock).toHaveBeenCalledTimes(2)
    })
  })

  describe('exportApi & skillsApi packages/resources', () => {
    it('exports drafts and handles 404 or non-JSON 502 without misreporting error codes', async () => {
      global.fetch = vi.fn().mockResolvedValue({
        ok: true,
        blob: async () => new Blob(['draft content'], { type: 'text/plain' }),
        headers: { get: (name: string) => (name === 'Content-Disposition' ? 'attachment; filename="drafts.txt"' : null) },
      })
      const mockLink = document.createElement('a')
      vi.spyOn(mockLink, 'click').mockImplementation(() => {})
      vi.spyOn(document, 'createElement').mockReturnValue(mockLink)
      global.URL.createObjectURL = vi.fn(() => 'blob:mock-url')
      global.URL.revokeObjectURL = vi.fn()

      await expect(exportApi.exportDrafts('project-1')).resolves.toEqual({ filename: 'drafts.txt' })
      expect(mockLink.click).toHaveBeenCalled()
      expect(mockLink.download).toBe('drafts.txt')

      mockFetchJson({ detail: 'ERR_EXPORT_NO_DRAFTS' }, false, 404)
      await expect(exportApi.exportDrafts('project-1')).rejects.toThrow(ApiError)

      mockFetchNonJson(502)
      await expect(exportApi.exportDrafts('project-1')).rejects.toSatisfy((err: unknown) =>
        err instanceof ApiError && err.status === 502 && err.errorCode !== 'ERR_EXPORT_NO_DRAFTS' && !err.message.includes('ERR_EXPORT_NO_DRAFTS'),
      )
      await expect(fileApi.upload('project-1', new File(['t'], 't.txt', { type: 'text/plain' }))).rejects.toSatisfy((err: unknown) =>
        err instanceof ApiError && err.status === 502 && err.errorCode !== 'ERR_FILE_TYPE_INVALID' && !err.message.includes('ERR_FILE_TYPE_INVALID'),
      )
    })

    it('imports/exports skill packages and encodes skill resource paths', async () => {
      const importResp = { skill: { id: 's1', name: 'Imported' }, warnings: ['scripts/run.py dropped'] }
      const fn = mockFetchJson(importResp)
      const file = new File(['x'], 'skill.zip', { type: 'application/zip' })
      expect(await skillsApi.importSkill(file)).toEqual(importResp)
      expect(fn.mock.calls[0][0]).toBe('/api/v1/skills/import')
      expect(fn.mock.calls[0][1].headers.Authorization).toBe('Bearer test-token')
      expect((fn.mock.calls[0][1].body as FormData).get('file')).toBe(file)

      const errPayload = { detail: 'ERR_SKILL_PACKAGE_INVALID', error_code: 'ERR_SKILL_PACKAGE_INVALID', error_detail: '技能包中包含重复的资源路径：references/a.md' }
      mockFetchJson(errPayload, false, 400)
      await expect(skillsApi.importSkill(file)).rejects.toMatchObject({ status: 400 })
      expect(apiErrorFromPayload).toHaveBeenCalledWith(400, errPayload)

      Object.assign(URL, { createObjectURL: vi.fn(() => 'blob:skill'), revokeObjectURL: vi.fn() })
      const clickSpy = vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(() => {})
      global.fetch = vi.fn().mockResolvedValue({
        ok: true, status: 200,
        headers: new Headers({ 'Content-Disposition': "attachment; filename=\"skill.zip\"; filename*=UTF-8''%E8%8A%82%E5%A5%8F.zip" }),
        blob: () => Promise.resolve(new Blob(['zip'])),
      })
      await skillsApi.exportSkill('s1', 'fallback')
      expect((clickSpy.mock.instances[0] as unknown as HTMLAnchorElement).download).toBe('节奏.zip')

      global.fetch = vi.fn().mockResolvedValue({ ok: true, status: 200, headers: new Headers(), blob: () => Promise.resolve(new Blob(['zip'])) })
      await skillsApi.exportSkill('s1', '我的技能')
      expect((clickSpy.mock.instances[1] as unknown as HTMLAnchorElement).download).toBe('我的技能.zip')

      mockApi.get.mockResolvedValue({ resources: [] })
      mockApi.put.mockResolvedValue({})
      mockApi.delete.mockResolvedValue({})
      await skillsApi.listResources('s1')
      await skillsApi.getResourceContent('s1', 'references/a b.md')
      await skillsApi.upsertResource('s1', 'references/a.md', 'hello')
      await skillsApi.deleteResource('s1', 'references/a b.md')
      expect(mockApi.get).toHaveBeenNthCalledWith(1, '/api/v1/skills/s1/resources')
      expect(mockApi.get).toHaveBeenNthCalledWith(2, '/api/v1/skills/s1/resources/content?path=references%2Fa%20b.md')
      expect(mockApi.put).toHaveBeenCalledWith('/api/v1/skills/s1/resources', { path: 'references/a.md', content: 'hello' })
      expect(mockApi.delete).toHaveBeenCalledWith('/api/v1/skills/s1/resources?path=references%2Fa%20b.md')
    })
  })
})
