import React from 'react';
import { act, render } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { api, clearApiEtagCache, clearAuthStorage } from '../apiClient';
import { AuthIdentityQueryBoundary, AuthProvider } from '../../contexts/AuthContext';
import { peekPreloadedFile, seedPreloadedFile } from '../preloadedFileCache';

function makeJwt(sub: string): string {
  const header = btoa(JSON.stringify({ alg: 'HS256', typ: 'JWT' }));
  const payload = btoa(JSON.stringify({ sub, typ: 'access', exp: Math.floor(Date.now() / 1000) + 3600 }));
  return `${header}.${payload}.sig`;
}

function makeJsonResponse(body: unknown, init: { status?: number; etag?: string } = {}): Response {
  const headers = new Headers({ 'Content-Type': 'application/json' });
  if (init.etag) headers.set('ETag', init.etag);
  return new Response(body === null ? null : JSON.stringify(body), {
    status: init.status ?? 200,
    headers,
  });
}

describe('apiClient app-level ETag / If-None-Match (304) LRU cache', () => {
  const originalFetch = globalThis.fetch;

  beforeEach(() => {
    clearApiEtagCache();
    localStorage.clear();
    sessionStorage.clear();
  });

  afterEach(() => {
    clearApiEtagCache();
    globalThis.fetch = originalFetch;
    vi.restoreAllMocks();
  });

  it('sends If-None-Match on repeat GET, returns a fresh clone on 304, and updates on 200', async () => {
    localStorage.setItem('access_token', makeJwt('user-a'));
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(
        makeJsonResponse({ id: 'file-1', nested: { count: 1 } }, { status: 200, etag: 'W/"v1"' }),
      )
      .mockResolvedValueOnce(new Response(null, { status: 304 }))
      .mockResolvedValueOnce(new Response(null, { status: 304 }))
      .mockResolvedValueOnce(
        makeJsonResponse({ id: 'file-1', nested: { count: 2 } }, { status: 200, etag: 'W/"v2"' }),
      );
    globalThis.fetch = fetchMock as unknown as typeof fetch;

    const first = await api.get<{ id: string; nested: { count: number } }>('/api/v1/files/file-1');
    expect(first).toEqual({ id: 'file-1', nested: { count: 1 } });
    // Caller mutating returned object must NOT corrupt cached JSON
    first.nested.count = 999;

    const second = await api.get<{ id: string; nested: { count: number } }>('/api/v1/files/file-1');
    expect(second).toEqual({ id: 'file-1', nested: { count: 1 } });
    expect(second).not.toBe(first);
    expect((fetchMock.mock.calls[1][1] as RequestInit).headers).toMatchObject({
      'If-None-Match': 'W/"v1"',
    });

    second.nested.count = 888;
    const third = await api.get<{ id: string; nested: { count: number } }>('/api/v1/files/file-1');
    expect(third).toEqual({ id: 'file-1', nested: { count: 1 } });

    const fourth = await api.get<{ id: string; nested: { count: number } }>('/api/v1/files/file-1');
    expect(fourth).toEqual({ id: 'file-1', nested: { count: 2 } });
  });

  it('skips ETag cache when caller passes explicit If-None-Match or cache: no-store', async () => {
    localStorage.setItem('access_token', makeJwt('user-a'));
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(makeJsonResponse({ v: 1 }, { status: 200, etag: 'W/"v1"' }))
      .mockResolvedValueOnce(makeJsonResponse({ v: 2 }, { status: 200, etag: 'W/"v2"' }))
      .mockResolvedValueOnce(makeJsonResponse({ v: 3 }, { status: 200, etag: 'W/"v3"' }));
    globalThis.fetch = fetchMock as unknown as typeof fetch;

    await api.get('/api/v1/skills');
    await api.get('/api/v1/skills', { cache: 'no-store' });
    expect((fetchMock.mock.calls[1][1] as RequestInit).headers).not.toHaveProperty('If-None-Match');

    await api.get('/api/v1/skills', { headers: { 'If-None-Match': 'W/"custom"' } });
    expect((fetchMock.mock.calls[2][1] as RequestInit).headers).toMatchObject({
      'If-None-Match': 'W/"custom"',
    });
  });

  it('invalidates matching resource GET entries on mutating requests (including file -> tree/bootstrap)', async () => {
    localStorage.setItem('access_token', makeJwt('user-a'));
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(makeJsonResponse({ id: 'f1', content: 'v1' }, { status: 200, etag: 'W/"f1-v1"' }))
      .mockResolvedValueOnce(makeJsonResponse({ tree: [] }, { status: 200, etag: 'W/"tree-v1"' }))
      .mockResolvedValueOnce(makeJsonResponse({ skills: [] }, { status: 200, etag: 'W/"skills-v1"' }))
      .mockResolvedValueOnce(makeJsonResponse({ id: 'f1', content: 'v2' }, { status: 200 }))
      .mockResolvedValueOnce(makeJsonResponse({ id: 'f1', content: 'v2' }, { status: 200, etag: 'W/"f1-v2"' }))
      .mockResolvedValueOnce(makeJsonResponse({ tree: ['f1'] }, { status: 200, etag: 'W/"tree-v2"' }))
      .mockResolvedValueOnce(new Response(null, { status: 304 }));
    globalThis.fetch = fetchMock as unknown as typeof fetch;

    await api.get('/api/v1/files/f1');
    await api.get('/api/v1/projects/p1/file-tree');
    await api.get('/api/v1/skills');

    // Mutate file f1 -> invalidates /api/v1/files/* AND /api/v1/projects/*/file-tree, but keeps /api/v1/skills
    await api.put('/api/v1/files/f1', { content: 'v2' });

    await api.get('/api/v1/files/f1');
    expect((fetchMock.mock.calls[4][1] as RequestInit).headers).not.toHaveProperty('If-None-Match');

    await api.get('/api/v1/projects/p1/file-tree');
    expect((fetchMock.mock.calls[5][1] as RequestInit).headers).not.toHaveProperty('If-None-Match');

    const skills = await api.get<{ skills: unknown[] }>('/api/v1/skills');
    expect(skills).toEqual({ skills: [] });
    expect((fetchMock.mock.calls[6][1] as RequestInit).headers).toMatchObject({
      'If-None-Match': 'W/"skills-v1"',
    });
  });

  it('isolates cached entries strictly by account scope and purges on clearAuthStorage', async () => {
    const fetchMock = vi
      .fn()
      .mockResolvedValueOnce(makeJsonResponse({ owner: 'A' }, { status: 200, etag: 'W/"a1"' }))
      .mockResolvedValueOnce(makeJsonResponse({ owner: 'B' }, { status: 200, etag: 'W/"b1"' }))
      .mockResolvedValueOnce(makeJsonResponse({ owner: 'A-fresh' }, { status: 200, etag: 'W/"a2"' }));
    globalThis.fetch = fetchMock as unknown as typeof fetch;

    localStorage.setItem('access_token', makeJwt('user-a'));
    expect(await api.get('/api/v1/subscription/quota')).toEqual({ owner: 'A' });

    // Switch to account B: must NOT send account A's ETag
    localStorage.setItem('access_token', makeJwt('user-b'));
    expect(await api.get('/api/v1/subscription/quota')).toEqual({ owner: 'B' });
    expect((fetchMock.mock.calls[1][1] as RequestInit).headers).not.toHaveProperty('If-None-Match');

    // Logout clears all cached ETags
    clearAuthStorage('user_initiated');
    localStorage.setItem('access_token', makeJwt('user-a'));
    expect(await api.get('/api/v1/subscription/quota')).toEqual({ owner: 'A-fresh' });
    expect((fetchMock.mock.calls[2][1] as RequestInit).headers).not.toHaveProperty('If-None-Match');
  });

  it('evicts oldest entries past 64-entry LRU cap', async () => {
    localStorage.setItem('access_token', makeJwt('user-a'));
    const fetchMock = vi.fn().mockImplementation(async (url: string) => {
      const id = String(url).split('/').pop();
      return makeJsonResponse({ id }, { status: 200, etag: `W/"${id}"` });
    });
    globalThis.fetch = fetchMock as unknown as typeof fetch;

    for (let i = 0; i < 65; i += 1) {
      await api.get(`/api/v1/files/f-${i}`);
    }

    // f-0 was evicted as oldest; f-64 is still cached
    await api.get('/api/v1/files/f-0');
    expect((fetchMock.mock.calls[65][1] as RequestInit).headers).not.toHaveProperty('If-None-Match');

    await api.get('/api/v1/files/f-64');
    expect((fetchMock.mock.calls[66][1] as RequestInit).headers).toMatchObject({
      'If-None-Match': 'W/"f-64"',
    });
  });

  it('purges ETag cache and preloadedFileCache inside AuthIdentityQueryBoundary on logout/account switch', async () => {
    const qc = new QueryClient();
    const tokenA = makeJwt('user-a');
    const userA = {
      id: 'user-a',
      username: 'usera',
      email: 'a@example.com',
      email_verified: true,
      is_active: true,
      is_superuser: false,
      created_at: '2026-12-05T00:00:00Z',
      updated_at: '2026-12-05T00:00:00Z',
    };
    localStorage.setItem('access_token', tokenA);
    localStorage.setItem('user', JSON.stringify(userA));
    localStorage.setItem('auth_validated_at', String(Date.now()));

    const fetchMock = vi.fn().mockImplementation(async (url: string) => {
      if (String(url).includes('/api/auth/me')) {
        return makeJsonResponse(userA, { status: 200 });
      }
      return makeJsonResponse({ quota: 3 }, { status: 200, etag: 'W/"q1"' });
    });
    globalThis.fetch = fetchMock as unknown as typeof fetch;

    const { unmount } = render(
      <QueryClientProvider client={qc}>
        <AuthProvider>
          <AuthIdentityQueryBoundary>
            <div>workspace</div>
          </AuthIdentityQueryBoundary>
        </AuthProvider>
      </QueryClientProvider>,
    );

    await api.get('/api/v1/subscription/quota');
    seedPreloadedFile(qc, 'user-a', 'proj-1', {
      id: 'f1',
      project_id: 'proj-1',
      title: 'Ch 1',
      file_type: 'draft',
      content: 'cached',
      order: 0,
      parent_id: null,
      revision: 1,
      created_at: '2026-12-05T00:00:00Z',
      updated_at: '2026-12-05T00:00:00Z',
    });
    expect(peekPreloadedFile(qc, 'user-a', 'proj-1', 'f1')?.id).toBe('f1');

    // Trigger same-tab logout transition -> AuthIdentityQueryBoundary transitions user-a -> null
    await act(async () => {
      window.dispatchEvent(new CustomEvent('auth:logout', { detail: { reason: 'test_switch' } }));
    });

    expect(peekPreloadedFile(qc, 'user-a', 'proj-1', 'f1')).toBeNull();
    // Next GET must NOT carry the old If-None-Match ETag
    localStorage.setItem('access_token', tokenA);
    const callIdx = fetchMock.mock.calls.length;
    await api.get('/api/v1/subscription/quota');
    expect((fetchMock.mock.calls[callIdx][1] as RequestInit).headers).not.toHaveProperty('If-None-Match');

    unmount();
    qc.clear();
  });
});
